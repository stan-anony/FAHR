import abc
import asyncio
import inspect
import logging
from dataclasses import dataclass
from functools import lru_cache, partial
from typing import Final, Literal, NotRequired

from typing_extensions import TypedDict

logger = logging.getLogger(__name__)

DEFAULT_GREP_TIMEOUT: Final = 15
"""Default timeout in seconds for one sync grep phase."""

ASYNC_GREP_TIMEOUT: Final = (2 * DEFAULT_GREP_TIMEOUT) + 5
"""Timeout in seconds for the async grep wrapper.

This gives `FilesystemBackend` enough headroom to finish the worst-case sync
path: ripgrep timeout, then Python fallback timeout.
"""

FileOperationError = Literal[
    "file_not_found",
    "permission_denied",
    "is_directory",
    "invalid_path",
]
"""Standardized error codes for file upload/download operations.

These represent common, recoverable errors that an LLM can understand and
potentially fix:

- `file_not_found`: The requested file doesn't exist (download)
- `permission_denied`: Access denied for the operation
- `is_directory`: Attempted to download a directory as a file
- `invalid_path`: Path syntax is malformed or contains invalid characters
"""


FILE_NOT_FOUND: Final = "file_not_found"
PERMISSION_DENIED: Final = "permission_denied"
IS_DIRECTORY: Final = "is_directory"
INVALID_PATH: Final = "invalid_path"


@dataclass
class FileDownloadResponse:


    path: str
    """The file path that was requested. Included for easy correlation when
    processing batch results, especially useful for error messages."""

    content: bytes | None = None
    """File contents as bytes on success, `None` on failure."""

    error: FileOperationError | str | None = None
    """A `FileOperationError` literal for known conditions, or a
    backend-specific error string when the failure cannot be normalized.

    `None` on success.
    """


@dataclass
class FileUploadResponse:


    path: str
    """The file path that was requested.

    Included for easy correlation when processing batch results and for clear
    error messages.
    """

    error: FileOperationError | str | None = None
    """A `FileOperationError` literal for known conditions, or a
    backend-specific error string when the failure cannot be normalized.

    `None` on success.
    """


class FileInfo(TypedDict):


    path: str
    """Absolute or relative file path."""

    is_dir: NotRequired[bool]
    """Whether the entry is a directory."""

    size: NotRequired[int]
    """File size in bytes (approximate)."""

    modified_at: NotRequired[str]
    """ISO 8601 timestamp of last modification, if known."""


class ContextLine(TypedDict):


    line: int
    """1-indexed line number of the context line."""

    text: str
    """Content of the context line."""


class GrepMatch(TypedDict):


    path: str
    """Path to the file containing the match."""

    line: int
    """1-indexed line number of the match."""

    text: str
    """Content of the matching line."""

    context_before: NotRequired[list[ContextLine]]
    """Context lines before the match.

    Present (alongside `context_after`) only when a backend was asked for
    `context_lines > 0` (via a backend-specific argument, e.g.
    `FilesystemBackend.grep`); both keys are set together on every match or on
    none. An empty list means no context lines were available on that side: the
    match sits at the file boundary, the adjacent line was itself a match
    (matches are never repeated as context), or the file could not be re-read
    (in which case the failure is reported in `GrepResult.error`).
    """

    context_after: NotRequired[list[ContextLine]]
    """Context lines after the match. See `context_before` for presence rules."""


class FileData(TypedDict):


    content: str
    """File content as a plain string (utf-8 text or base64-encoded binary)."""

    encoding: str
    """Content encoding: `"utf-8"` for text, `"base64"` for binary."""

    created_at: NotRequired[str]
    """ISO 8601 timestamp of file creation."""

    modified_at: NotRequired[str]
    """ISO 8601 timestamp of last modification."""


@dataclass
class ReadResult:


    error: str | None = None
    """Error message on failure, `None` on success."""

    file_data: FileData | None = None
    """File data on success, `None` on failure."""

    total_lines: int | None = None
    """Total number of source lines when the backend can determine it."""

    start_line: int | None = None
    """1-indexed first source line returned in `file_data`."""

    end_line: int | None = None
    """1-indexed last source line returned in `file_data`."""

    next_offset: int | None = None
    """0-indexed offset for the next unread source line."""

    no_lines_requested: bool = False
    """The read asked for zero lines and the file was never inspected.

    Set by backends when a non-positive `limit` short-circuits the read, so
    the middleware can tell a never-inspected window apart from a file that
    was inspected and is genuinely empty — both otherwise arrive as empty
    content with no pagination metadata.
    """

    def __post_init__(self) -> None:

        if (self.start_line is None) != (self.end_line is None):
            msg = "ReadResult.start_line and end_line must be set together or both left unset"
            raise ValueError(msg)
        if self.no_lines_requested and (
            self.error is not None or self.start_line is not None or self.next_offset is not None or self.total_lines is not None
        ):
            msg = "ReadResult.no_lines_requested describes an uninspected window; it cannot be combined with error or pagination fields"
            raise ValueError(msg)
        if self.next_offset is not None and self.start_line is None:
            msg = "ReadResult.next_offset requires start_line and end_line to be set"
            raise ValueError(msg)
        if self.total_lines is not None and self.start_line is None:
            msg = "ReadResult.total_lines requires start_line and end_line to be set"
            raise ValueError(msg)


        if self.start_line is not None and self.end_line is not None:
            if self.start_line < 1 or self.end_line < self.start_line:
                msg = f"ReadResult window must satisfy 1 <= start_line <= end_line, got start_line={self.start_line}, end_line={self.end_line}"
                raise ValueError(msg)
            if self.total_lines is not None and self.total_lines < self.end_line:
                msg = f"ReadResult.total_lines ({self.total_lines}) cannot be less than end_line ({self.end_line})"
                raise ValueError(msg)
            if self.next_offset is not None and self.next_offset != self.end_line:
                msg = f"ReadResult.next_offset ({self.next_offset}) must equal end_line ({self.end_line}), the 0-indexed line after the last shown"
                raise ValueError(msg)


@dataclass
class WriteResult:


    error: str | None = None
    path: str | None = None


@dataclass
class EditResult:


    error: str | None = None
    path: str | None = None
    occurrences: int | None = None


@dataclass
class DeleteResult:


    error: str | None = None
    path: str | None = None


@dataclass
class LsResult:


    error: str | None = None
    entries: list["FileInfo"] | None = None


@dataclass
class GrepResult:


    error: str | None = None
    matches: list["GrepMatch"] | None = None
    truncated: bool = False


def _apply_grep_max_count(result: GrepResult, max_count: int | None) -> GrepResult:

    if max_count is None or result.matches is None or len(result.matches) <= max_count:
        return result
    return GrepResult(error=result.error, matches=result.matches[:max_count], truncated=True)


@dataclass
class GlobResult:


    error: str | None = None
    matches: list["FileInfo"] | None = None
    truncated: bool = False


class BackendProtocol(abc.ABC):  # noqa: B024


    def ls(self, path: str) -> "LsResult":

        raise NotImplementedError

    async def als(self, path: str) -> "LsResult":

        return await asyncio.to_thread(self.ls, path)

    def read(
        self,
        file_path: str,
        offset: int = 0,
        limit: int = 2000,
    ) -> ReadResult:

        raise NotImplementedError

    async def aread(
        self,
        file_path: str,
        offset: int = 0,
        limit: int = 2000,
    ) -> ReadResult:

        return await asyncio.to_thread(self.read, file_path, offset, limit)

    def grep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
    ) -> "GrepResult":

        raise NotImplementedError

    async def agrep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
    ) -> "GrepResult":

        grep_kwargs = {"max_count": max_count} if _method_accepts_max_count(type(self), "grep") else {}
        grep_call = partial(self.grep, pattern, path, glob, **grep_kwargs)
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(grep_call),
                timeout=ASYNC_GREP_TIMEOUT,
            )
            return _apply_grep_max_count(result, max_count)
        except TimeoutError:
            logger.warning(
                "agrep timed out after %ds (pattern=%r, path=%r, glob=%r)",
                ASYNC_GREP_TIMEOUT,
                pattern,
                path,
                glob,
            )
            return GrepResult(
                error=f"Error: grep timed out after {ASYNC_GREP_TIMEOUT}s. Try a more specific pattern or a narrower path.",
            )

    def glob(self, pattern: str, path: str | None = None) -> "GlobResult":

        raise NotImplementedError

    async def aglob(self, pattern: str, path: str | None = None) -> "GlobResult":

        return await asyncio.to_thread(self.glob, pattern, path)

    def write(
        self,
        file_path: str,
        content: str,
    ) -> WriteResult:

        raise NotImplementedError

    async def awrite(
        self,
        file_path: str,
        content: str,
    ) -> WriteResult:

        return await asyncio.to_thread(self.write, file_path, content)

    def edit(
        self,
        file_path: str,
        old_string: str,
        new_string: str,
        replace_all: bool = False,  # noqa: FBT001, FBT002
    ) -> EditResult:

        raise NotImplementedError

    async def aedit(
        self,
        file_path: str,
        old_string: str,
        new_string: str,
        replace_all: bool = False,  # noqa: FBT001, FBT002
    ) -> EditResult:

        return await asyncio.to_thread(self.edit, file_path, old_string, new_string, replace_all)

    def delete(self, file_path: str) -> DeleteResult:

        raise NotImplementedError

    async def adelete(self, file_path: str) -> DeleteResult:

        return await asyncio.to_thread(self.delete, file_path)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:

        raise NotImplementedError

    async def aupload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:

        return await asyncio.to_thread(self.upload_files, files)

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:

        raise NotImplementedError

    async def adownload_files(self, paths: list[str]) -> list[FileDownloadResponse]:

        return await asyncio.to_thread(self.download_files, paths)


@dataclass
class ExecuteResponse:


    output: str
    """Combined stdout and stderr output of the executed command."""

    exit_code: int | None = None
    """The process exit code.

    0 indicates success, non-zero indicates failure. `None` means the exit code
    could not be determined.
    """

    truncated: bool = False
    """Whether the output was truncated due to backend limitations."""


class ExecuteArtifact(TypedDict):


    exit_code: NotRequired[int]
    """The command's exit status. 0 indicates success, non-zero indicates failure.

    Omitted when the exit code could not be determined.
    """


@dataclass(frozen=True, slots=True)
class ExecuteOffloadResult:


    offloaded: bool
    """Whether the output was left at the capture path.

    When `True`, `response.output` holds only a head/tail preview and the full
    output lives at the capture path on the sandbox filesystem. When `False`,
    `response.output` is the complete output.
    """

    response: ExecuteResponse
    """The command result. `response.truncated` indicates the output hit the size cap."""


class SandboxBackendProtocol(BackendProtocol):


    @property
    def id(self) -> str:

        raise NotImplementedError

    def execute(
        self,
        command: str,
        *,
        timeout: int | None = None,
    ) -> ExecuteResponse:

        raise NotImplementedError

    async def aexecute(
        self,
        command: str,
        *,


        timeout: int | None = None,  # noqa: ASYNC109
    ) -> ExecuteResponse:


        if timeout is not None and execute_accepts_timeout(type(self)):
            return await asyncio.to_thread(self.execute, command, timeout=timeout)
        return await asyncio.to_thread(self.execute, command)


@lru_cache(maxsize=256)
def _method_accepts_max_count(cls: type[BackendProtocol], method_name: Literal["grep", "agrep"]) -> bool:

    try:
        sig = inspect.signature(getattr(cls, method_name))
    except (AttributeError, ValueError, TypeError):
        logger.warning(
            "Could not inspect signature of %s.%s; assuming max_count is not supported. "
            "The cap will be enforced after the search instead of bounding it, so a huge "
            "result set is fully materialized before being trimmed.",
            cls.__qualname__,
            method_name,
            exc_info=True,
        )
        return False
    return "max_count" in sig.parameters or any(parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in sig.parameters.values())


@lru_cache(maxsize=128)
def execute_accepts_timeout(cls: type[SandboxBackendProtocol]) -> bool:

    try:
        sig = inspect.signature(cls.execute)
    except (ValueError, TypeError):
        logger.warning(
            "Could not inspect signature of %s.execute; assuming timeout is not supported. This may indicate a backend packaging issue.",
            cls.__qualname__,
            exc_info=True,
        )
        return False
    else:
        return "timeout" in sig.parameters


def _supports_delete(backend: BackendProtocol) -> bool:

    return type(backend).delete is not BackendProtocol.delete
