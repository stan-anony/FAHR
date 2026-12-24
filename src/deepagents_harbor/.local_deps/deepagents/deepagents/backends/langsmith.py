from __future__ import annotations

import base64
import logging
from typing import TYPE_CHECKING

from deepagents.backends.protocol import (
    ExecuteResponse,
    FileData,
    FileDownloadResponse,
    FileUploadResponse,
    ReadResult,
    WriteResult,
)
from deepagents.backends.sandbox import (
    MAX_BINARY_BYTES,
    MAX_OUTPUT_BYTES,
    TRUNCATION_MSG,
    BaseSandbox,
)
from deepagents.backends.utils import _get_backend_read_file_type, normalize_read_bounds

if TYPE_CHECKING:
    from langsmith.sandbox import AsyncSandbox, AsyncSandboxClient, ExecutionResult, Sandbox

logger = logging.getLogger(__name__)


def _execute_response(result: ExecutionResult) -> ExecuteResponse:

    output = result.stdout or ""
    if result.stderr:
        output += "\n" + result.stderr if output else result.stderr
    return ExecuteResponse(output=output, exit_code=result.exit_code, truncated=False)


def _binary_read_result(file_path: str, raw: bytes) -> ReadResult:

    if len(raw) > MAX_BINARY_BYTES:
        return ReadResult(error=(f"File '{file_path}': Binary file exceeds maximum preview size of {MAX_BINARY_BYTES} bytes"))
    return ReadResult(
        file_data=FileData(
            content=base64.b64encode(raw).decode("ascii"),
            encoding="base64",
        )
    )


class LangSmithSandbox(BaseSandbox):


    enable_capture_offload = True

    def __init__(self, sandbox: Sandbox) -> None:

        self._sandbox = sandbox
        self._default_timeout: int = 30 * 60
        self._async_sandbox: AsyncSandbox | None = None
        self._async_client: AsyncSandboxClient | None = None

    @property
    def id(self) -> str:

        return self._sandbox.name

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:

        effective_timeout = timeout if timeout is not None else self._default_timeout
        return _execute_response(self._sandbox.run(command, timeout=effective_timeout))

    def _aget_sandbox(self) -> AsyncSandbox:

        if self._async_sandbox is None:


            self._async_client = self._sandbox._client.to_async()
            self._async_sandbox = self._sandbox.to_async(client=self._async_client)
        return self._async_sandbox

    async def aexecute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:  # noqa: ASYNC109

        effective_timeout = timeout if timeout is not None else self._default_timeout
        sandbox = self._aget_sandbox()
        return _execute_response(await sandbox.run(command, timeout=effective_timeout))

    async def aclose(self) -> None:

        client = self._async_client
        self._async_sandbox = self._async_client = None
        if client is not None:
            await client.aclose()

    def write(self, file_path: str, content: str) -> WriteResult:

        from langsmith.sandbox import SandboxClientError  # noqa: PLC0415

        preflight_error = self._write_preflight(file_path)
        if preflight_error is not None:
            return preflight_error

        try:
            self._sandbox.write(file_path, content.encode("utf-8"))
            return WriteResult(path=file_path)
        except SandboxClientError as e:
            return WriteResult(error=f"Failed to write file '{file_path}': {e}")

    def read(  # noqa: PLR0911
        self,
        file_path: str,
        offset: int = 0,
        limit: int = 2000,
    ) -> ReadResult:

        from langsmith.sandbox import ResourceNotFoundError, SandboxClientError  # noqa: PLC0415

        try:
            raw = self._sandbox.read(file_path)
        except ResourceNotFoundError:
            return ReadResult(error=f"File '{file_path}': file_not_found")
        except SandboxClientError as e:
            logger.warning("LangSmith read failed for %s: %s", file_path, e)
            return ReadResult(error=f"File '{file_path}': {type(e).__name__}: {e}")

        if not raw:
            return ReadResult(
                file_data=FileData(
                    content="System reminder: File exists but has empty contents",
                    encoding="utf-8",
                )
            )


        if _get_backend_read_file_type(file_path) != "text":
            return _binary_read_result(file_path, raw)

        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:


            logger.info(
                "Text-extension file %s contained invalid UTF-8; returning as base64",
                file_path,
            )
            return _binary_read_result(file_path, raw)


        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        lines = normalized.split("\n")
        if lines and lines[-1] == "":
            lines.pop()

        offset, limit = normalize_read_bounds(offset, limit)


        if limit <= 0:
            return ReadResult(file_data=FileData(content="", encoding="utf-8"), no_lines_requested=True)

        total_lines = len(lines)
        if not lines or offset >= total_lines:
            return ReadResult(error=f"File '{file_path}': Line offset {offset} exceeds file length ({total_lines} lines)")

        page = lines[offset : offset + limit]
        content = "\n".join(page)
        returned_lines = len(page)


        encoded = content.encode("utf-8")
        msg_bytes = TRUNCATION_MSG.encode("utf-8")
        effective_limit = MAX_OUTPUT_BYTES - len(msg_bytes)
        if len(encoded) > effective_limit:
            truncated = encoded[:effective_limit].decode("utf-8", errors="ignore")


            returned_lines = truncated.count("\n") or 1
            content = truncated + TRUNCATION_MSG

        end_line = offset + returned_lines
        next_offset = end_line if end_line < total_lines else None

        return ReadResult(
            file_data=FileData(content=content, encoding="utf-8"),
            total_lines=total_lines,
            start_line=offset + 1,
            end_line=end_line,
            next_offset=next_offset,
        )

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:

        from langsmith.sandbox import ResourceNotFoundError, SandboxClientError  # noqa: PLC0415

        responses: list[FileDownloadResponse] = []
        for path in paths:
            if not path.startswith("/"):
                responses.append(FileDownloadResponse(path=path, content=None, error="invalid_path"))
                continue
            try:
                content = self._sandbox.read(path)
                responses.append(FileDownloadResponse(path=path, content=content, error=None))
            except ResourceNotFoundError:
                responses.append(FileDownloadResponse(path=path, content=None, error="file_not_found"))
            except SandboxClientError as e:
                msg = str(e).lower()
                error = "is_directory" if "is a directory" in msg else "file_not_found"
                responses.append(FileDownloadResponse(path=path, content=None, error=error))
        return responses

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:

        from langsmith.sandbox import SandboxClientError  # noqa: PLC0415

        responses: list[FileUploadResponse] = []
        for path, content in files:
            if not path.startswith("/"):
                responses.append(FileUploadResponse(path=path, error="invalid_path"))
                continue
            try:
                self._sandbox.write(path, content)
                responses.append(FileUploadResponse(path=path, error=None))
            except SandboxClientError as e:
                logger.debug("Failed to upload %s: %s", path, e)
                responses.append(FileUploadResponse(path=path, error="permission_denied"))
        return responses
