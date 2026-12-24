import asyncio
import base64
import errno
import functools
import json
import logging
import os
import shutil
import subprocess
import threading
import time
from bisect import bisect_left, bisect_right
from datetime import datetime
from pathlib import Path

from deepagents.backends.protocol import (
    ASYNC_GREP_TIMEOUT,
    DEFAULT_GREP_TIMEOUT,
    FILE_NOT_FOUND,
    INVALID_PATH,
    IS_DIRECTORY,
    PERMISSION_DENIED,
    BackendProtocol,
    ContextLine,
    DeleteResult,
    EditResult,
    FileData,
    FileDownloadResponse,
    FileInfo,
    FileOperationError,
    FileUploadResponse,
    GlobResult,
    GrepMatch,
    GrepResult,
    LsResult,
    ReadResult,
    WriteResult,
)
from deepagents.backends.utils import (
    MAX_VIDEO_INPUT_BYTES,
    _get_backend_read_file_type,
    check_empty_content,
    compile_grep_include_glob,
    compile_recursive_glob,
    perform_string_replacement,
    slice_read_response,
)

logger = logging.getLogger(__name__)

_DEFAULT_GLOB_TIMEOUT = 5
"""Wall-clock budget in seconds for a single local `glob` walk.

A fixed bound keeps `glob` from hanging on huge or slow trees; when it elapses
the walk returns whatever it found so far with `GlobResult.truncated=True`
rather than erroring. Kept below the middleware's `GLOB_TIMEOUT`
(`deepagents.middleware.filesystem.GLOB_TIMEOUT`, currently 10s) so the backend
returns partial results before that outer net abandons the call; the ordering is
guarded by `test_glob_backend_budget_below_middleware_deadline`.
"""

_RIPGREP_STDERR_CAPTURE_LIMIT = 500
"""Maximum stderr characters retained for ripgrep error diagnostics."""

_RIPGREP_STDERR_READ_SIZE = 8192
"""Number of stderr characters read per chunk while draining ripgrep."""


@functools.cache
def _resolve_ripgrep_path() -> str | None:
    """Locate the `rg` executable on `PATH`, cached for the process lifetime.

    Logs an `INFO`-level message exactly once if ripgrep is not found so
    operators can diagnose silent slow-path searches when `rg` is installed
    but not visible on the agent's `PATH` (common in sandboxed or
    stripped-environment launchers).

    Returns:
        Absolute path to `rg`, or `None` if not on `PATH`.
    """
    path = shutil.which("rg")
    if path is None:
        logger.info(
            "ripgrep ('rg') not found on PATH; using Python grep fallback. Install ripgrep for faster searches and automatic .gitignore handling."
        )
    return path


class FilesystemBackend(BackendProtocol):


    def __init__(
        self,
        root_dir: str | Path | None = None,
        virtual_mode: bool = True,  # noqa: FBT001, FBT002
        max_file_size_mb: int = 10,
    ) -> None:

        self.cwd = Path(root_dir).resolve() if root_dir else Path.cwd()
        self.virtual_mode = virtual_mode
        self.max_file_size_bytes = max_file_size_mb * 1024 * 1024

    def _resolve_path(self, key: str) -> Path:

        if self.virtual_mode:
            vpath = key if key.startswith("/") else "/" + key
            if ".." in vpath or vpath.startswith("~"):
                msg = "Path traversal not allowed"
                raise ValueError(msg)
            full = (self.cwd / vpath.lstrip("/")).resolve()
            try:
                full.relative_to(self.cwd)
            except ValueError:
                msg = f"Path:{full} outside root directory: {self.cwd}"
                raise ValueError(msg) from None
            _raise_if_symlink_loop(full)
            return full

        path = Path(key)
        if path.is_absolute():
            _raise_if_symlink_loop(path)
            return path
        resolved = (self.cwd / path).resolve()
        _raise_if_symlink_loop(resolved)
        return resolved

    def _to_virtual_path(self, path: Path) -> str:

        return "/" + path.resolve().relative_to(self.cwd).as_posix()

    def _display_path(self, path: Path) -> str:

        if not self.virtual_mode:
            return str(path)
        try:
            return self._to_virtual_path(path)
        except (ValueError, OSError, RuntimeError):
            return path.name or "/"

    def ls(self, path: str) -> LsResult:  # noqa: C901, PLR0912, PLR0915

        try:
            dir_path = self._resolve_path(path)
            if not dir_path.exists():
                return LsResult(error=f"Path '{path}': path_not_found", entries=None)
            if not dir_path.is_dir():
                return LsResult(error=f"Path '{path}': not_a_directory", entries=None)
        except (OSError, RuntimeError) as e:
            msg = f"Cannot list '{path}': {e}"
            logger.warning("%s", msg)
            return LsResult(error=msg, entries=None)

        results: list[FileInfo] = []
        errors: list[str] = []


        cwd_str = str(self.cwd)
        if not cwd_str.endswith("/"):
            cwd_str += "/"


        try:
            for child_path in dir_path.iterdir():
                try:
                    is_file = child_path.is_file()
                    is_dir = child_path.is_dir()
                except (OSError, RuntimeError) as e:
                    msg = f"child error: cannot stat '{child_path}': {e}"
                    logger.warning("%s", msg)
                    errors.append(msg)
                    continue

                abs_path = str(child_path)
                if not is_file and not is_dir:


                    try:
                        if child_path.is_symlink():
                            child_path.resolve()
                            _raise_if_symlink_loop(child_path)
                    except (OSError, RuntimeError) as e:
                        msg = f"child error: cannot resolve '{child_path}': {e}"
                        logger.warning("%s", msg)
                        errors.append(msg)
                    continue

                if not self.virtual_mode:

                    if is_file:
                        try:
                            st = child_path.stat()
                            results.append(
                                {
                                    "path": abs_path,
                                    "is_dir": False,
                                    "size": int(st.st_size),
                                    "modified_at": datetime.fromtimestamp(st.st_mtime).isoformat(),  # noqa: DTZ006
                                }
                            )
                        except OSError:
                            results.append({"path": abs_path, "is_dir": False})
                    elif is_dir:
                        try:
                            st = child_path.stat()
                            results.append(
                                {
                                    "path": abs_path + "/",
                                    "is_dir": True,
                                    "size": 0,
                                    "modified_at": datetime.fromtimestamp(st.st_mtime).isoformat(),  # noqa: DTZ006
                                }
                            )
                        except OSError:
                            results.append({"path": abs_path + "/", "is_dir": True})
                else:

                    try:
                        virt_path = self._to_virtual_path(child_path)
                    except ValueError:
                        logger.debug("Skipping path outside root: %s", child_path)
                        continue
                    except (OSError, RuntimeError) as e:
                        msg = f"child error: cannot resolve '{child_path}': {e}"
                        logger.warning("%s", msg)
                        errors.append(msg)
                        continue

                    if is_file:
                        try:
                            st = child_path.stat()
                            results.append(
                                {
                                    "path": virt_path,
                                    "is_dir": False,
                                    "size": int(st.st_size),
                                    "modified_at": datetime.fromtimestamp(st.st_mtime).isoformat(),  # noqa: DTZ006
                                }
                            )
                        except OSError:
                            results.append({"path": virt_path, "is_dir": False})
                    elif is_dir:
                        try:
                            st = child_path.stat()
                            results.append(
                                {
                                    "path": virt_path + "/",
                                    "is_dir": True,
                                    "size": 0,
                                    "modified_at": datetime.fromtimestamp(st.st_mtime).isoformat(),  # noqa: DTZ006
                                }
                            )
                        except OSError:
                            results.append({"path": virt_path + "/", "is_dir": True})
        except (OSError, RuntimeError) as e:


            msg = f"Listing of '{path}' aborted: {e}"
            logger.warning("%s", msg)
            errors.append(msg)


        results.sort(key=lambda x: x.get("path", ""))


        error = "\n".join(sorted(errors)) if errors else None
        return LsResult(error=error, entries=results)

    def read(
        self,
        file_path: str,
        offset: int = 0,
        limit: int = 2000,
    ) -> ReadResult:

        try:
            resolved_path = self._resolve_path(file_path)
        except (OSError, RuntimeError) as e:
            return ReadResult(error=f"Error reading file '{file_path}': {e}")

        try:
            if not resolved_path.exists() or not resolved_path.is_file():
                return ReadResult(error=f"File '{file_path}' not found")

            fd = os.open(resolved_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            try:
                file_type = _get_backend_read_file_type(file_path)
                if file_type != "text":
                    if file_type == "video" and os.fstat(fd).st_size > MAX_VIDEO_INPUT_BYTES:
                        return ReadResult(error=f"Video file exceeds maximum input size of {MAX_VIDEO_INPUT_BYTES} bytes")
                    with os.fdopen(fd, "rb") as f:
                        fd = -1
                        raw = f.read()
                    encoded = base64.standard_b64encode(raw).decode("ascii")
                    file_data = FileData(content=encoded, encoding="base64")
                else:
                    with os.fdopen(fd, "r", encoding="utf-8") as f:
                        fd = -1
                        content = f.read()
            finally:
                if fd >= 0:
                    os.close(fd)

            if file_type == "text":
                empty_msg = check_empty_content(content)
                if empty_msg:
                    file_data = FileData(content=empty_msg, encoding="utf-8")
                else:


                    return slice_read_response(FileData(content=content, encoding="utf-8"), offset, limit)

            return ReadResult(file_data=file_data)
        except (OSError, UnicodeDecodeError) as e:
            return ReadResult(error=f"Error reading file '{file_path}': {e}")

    def write(
        self,
        file_path: str,
        content: str,
    ) -> WriteResult:

        try:
            resolved_path = self._resolve_path(file_path)
        except (OSError, RuntimeError) as e:
            return WriteResult(error=f"Error writing file '{file_path}': {e}")

        try:

            resolved_path.parent.mkdir(parents=True, exist_ok=True)


            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(resolved_path, flags, 0o644)


            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.write(content)

            return WriteResult(path=file_path)
        except (OSError, UnicodeEncodeError) as e:
            return WriteResult(error=f"Error writing file '{file_path}': {e}")

    def edit(
        self,
        file_path: str,
        old_string: str,
        new_string: str,
        replace_all: bool = False,  # noqa: FBT001, FBT002
    ) -> EditResult:

        try:
            resolved_path = self._resolve_path(file_path)
        except (OSError, RuntimeError) as e:
            return EditResult(error=f"Error editing file '{file_path}': {e}")

        try:
            if not resolved_path.exists() or not resolved_path.is_file():
                return EditResult(error=f"Error: File '{file_path}' not found")


            fd = os.open(resolved_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd, "r", encoding="utf-8") as f:
                content = f.read()


            old_string = old_string.replace("\r\n", "\n").replace("\r", "\n")
            new_string = new_string.replace("\r\n", "\n").replace("\r", "\n")

            result = perform_string_replacement(content, old_string, new_string, replace_all)

            if isinstance(result, str):
                return EditResult(error=result)

            new_content, occurrences = result


            flags = os.O_WRONLY | os.O_TRUNC
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(resolved_path, flags)
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.write(new_content)

            return EditResult(path=file_path, occurrences=int(occurrences))
        except (OSError, UnicodeDecodeError, UnicodeEncodeError) as e:
            return EditResult(error=f"Error editing file '{file_path}': {e}")

    def delete(self, file_path: str) -> DeleteResult:

        try:
            resolved_path = self._resolve_path(file_path)
        except (OSError, RuntimeError) as e:
            return DeleteResult(error=f"Error deleting '{file_path}': {e}")

        try:
            if not resolved_path.exists() and not resolved_path.is_symlink():
                return DeleteResult(error=f"Error: '{file_path}' not found")
            if resolved_path.is_symlink():
                resolved_path.unlink()
            elif resolved_path.is_dir():
                shutil.rmtree(resolved_path)
            else:
                resolved_path.unlink()
            return DeleteResult(path=file_path)
        except (OSError, RuntimeError) as e:
            return DeleteResult(error=f"Error deleting '{file_path}': {e}")

    def grep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
        context_lines: int = 0,
    ) -> GrepResult:

        if context_lines < 0:
            msg = "context_lines must be non-negative"
            raise ValueError(msg)


        try:
            base_full = self._resolve_path(path or ".")
        except ValueError:
            return GrepResult(matches=[])
        except (OSError, RuntimeError) as e:
            search_path = path or "."
            return GrepResult(error=f"Error searching path '{search_path}': {e}", matches=[])

        try:
            if not base_full.exists():
                return GrepResult(matches=[])
        except OSError as e:
            search_path = path or "."
            return GrepResult(error=f"Error searching path '{search_path}': {e}", matches=[])


        results, truncated = self._ripgrep_search(pattern, base_full, glob, max_count)
        context_newline = "\n"
        partial_error: str | None = None
        if results is None:

            results, truncated, partial_error = self._python_search(pattern, base_full, glob, max_count=max_count)
            context_newline = None

        matches: list[GrepMatch] = []
        for fpath, items in results.items():
            for line_num, line_text in items:
                matches.append({"path": fpath, "line": int(line_num), "text": line_text})
        if context_lines:
            partial_error = self._apply_grep_context(
                matches,
                context_lines,
                partial_error,
                pattern,
                newline=context_newline,
            )
        return GrepResult(error=partial_error, matches=matches, truncated=truncated)

    def _apply_grep_context(
        self,
        matches: list[GrepMatch],
        context_lines: int,
        partial_error: str | None,
        pattern: str,
        *,
        newline: str | None,
    ) -> str | None:

        unreadable = self._add_grep_context(matches, context_lines, pattern, newline=newline)
        if not unreadable:
            return partial_error
        joined = ", ".join(sorted(unreadable))
        context_error = f"Error: could not read context for {len(unreadable)} file(s) (non-UTF-8 or unreadable): {joined}"
        return f"{partial_error}\n{context_error}" if partial_error else context_error

    @staticmethod
    def _grep_context_ranges(file_matches: list[GrepMatch], context_lines: int) -> list[tuple[int, int]]:

        line_ranges: list[tuple[int, int]] = []
        for line_num in sorted(match["line"] for match in file_matches):
            start = max(1, line_num - context_lines)
            end = line_num + context_lines
            if line_ranges and start <= line_ranges[-1][1] + 1:
                line_ranges[-1] = (line_ranges[-1][0], max(line_ranges[-1][1], end))
            else:
                line_ranges.append((start, end))
        return line_ranges

    def _read_grep_context(
        self,
        file_path: str,
        line_ranges: list[tuple[int, int]],
        *,
        newline: str | None = None,
    ) -> tuple[dict[int, str], bool]:

        context: dict[int, str] = {}
        try:
            resolved_path = self._resolve_path(file_path)
            with resolved_path.open(encoding="utf-8", errors="strict", newline=newline) as handle:
                range_index = 0
                for line_num, raw_line in enumerate(handle, 1):
                    while range_index < len(line_ranges) and line_num > line_ranges[range_index][1]:
                        range_index += 1
                    if range_index == len(line_ranges):
                        break
                    if line_num >= line_ranges[range_index][0]:
                        text = raw_line[:-2] if raw_line.endswith("\r\n") else raw_line.removesuffix("\n")
                        context[line_num] = text
        except (OSError, RuntimeError, UnicodeDecodeError, ValueError) as e:


            logger.debug("Could not read grep context for %s: %s", file_path, e)
            return {}, False
        return context, True

    def _add_grep_context(
        self,
        matches: list[GrepMatch],
        context_lines: int,
        pattern: str,
        *,
        newline: str | None,
    ) -> list[str]:

        matches_by_path: dict[str, list[GrepMatch]] = {}
        for match in matches:
            matches_by_path.setdefault(match["path"], []).append(match)

        unreadable: list[str] = []
        for file_path, file_matches in matches_by_path.items():
            context, ok = self._read_grep_context(
                file_path,
                self._grep_context_ranges(file_matches, context_lines),
                newline=newline,
            )
            if not ok:
                unreadable.append(file_path)
            match_numbers = {match["line"] for match in file_matches}


            sorted_context = sorted(context.items())
            context_items: list[ContextLine] = [
                {"line": number, "text": text} for number, text in sorted_context if number not in match_numbers and pattern not in text
            ]
            context_numbers = [item["line"] for item in context_items]
            for match in file_matches:
                line_num = match["line"]
                before_start = bisect_left(context_numbers, max(1, line_num - context_lines))
                before_end = bisect_left(context_numbers, line_num)
                after_start = bisect_right(context_numbers, line_num)
                after_end = bisect_right(context_numbers, line_num + context_lines)
                match["context_before"] = context_items[before_start:before_end]
                match["context_after"] = context_items[after_start:after_end]
        return unreadable

    async def agrep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
        context_lines: int = 0,
    ) -> GrepResult:


        if context_lines < 0:
            msg = "context_lines must be non-negative"
            raise ValueError(msg)
        if context_lines == 0:
            return await super().agrep(pattern, path, glob, max_count=max_count)
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(
                    self.grep,
                    pattern,
                    path,
                    glob,
                    max_count=max_count,
                    context_lines=context_lines,
                ),
                timeout=ASYNC_GREP_TIMEOUT,
            )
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

    def _ripgrep_search(  # noqa: C901, PLR0911, PLR0912, PLR0915
        self,
        pattern: str,
        base_full: Path,
        include_glob: str | None,
        max_count: int | None = None,
    ) -> tuple[dict[str, list[tuple[int, str]]] | None, bool]:

        rg_path = _resolve_ripgrep_path()
        if rg_path is None:
            return None, False

        cmd = [rg_path, "--json", "-F"]  
        if max_count is not None:


            cmd.extend(["-m", str(max_count + 1)])
        if include_glob:
            cmd.extend(["--glob", include_glob])


        rg_cwd: str | None = None
        if base_full.is_dir():
            cmd.extend(["--", pattern, "."])
            rg_cwd = str(base_full)
        else:
            cmd.extend(["--", pattern, str(base_full)])

        try:
            proc = subprocess.Popen(  # noqa: S603
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=rg_cwd,
            )
        except (FileNotFoundError, PermissionError, NotADirectoryError) as e:


            logger.warning("ripgrep subprocess failed (%s: %s); using Python grep fallback", type(e).__name__, e)
            _resolve_ripgrep_path.cache_clear()
            return None, False

        stderr_chunks: list[str] = []
        stderr_thread = threading.Thread(
            target=self._drain_ripgrep_stderr,
            args=(proc, stderr_chunks),
            daemon=True,
        )
        stderr_thread.start()

        results: dict[str, list[tuple[int, str]]] = {}
        base_resolved = base_full.resolve()
        total = 0
        truncated = False


        timed_out = threading.Event()

        def _kill_on_timeout() -> None:
            timed_out.set()
            proc.kill()

        timer = threading.Timer(DEFAULT_GREP_TIMEOUT, _kill_on_timeout)
        timer.start()
        try:


            assert proc.stdout is not None  # noqa: S101
            for line in proc.stdout:
                parsed = self._parse_rg_match(line, base_full, base_resolved)
                if parsed is None:
                    continue
                virt, ln, lt = parsed
                if max_count is not None and total >= max_count:


                    truncated = True
                    proc.terminate()
                    break
                results.setdefault(virt, []).append((ln, lt))
                total += 1
        finally:
            timer.cancel()
            self._reap_ripgrep(proc)
            stderr_thread.join()
            if proc.stderr is not None:
                proc.stderr.close()
            stderr = "".join(stderr_chunks)

        if timed_out.is_set():
            if results:
                logger.warning("ripgrep timed out after %ds; returning partial results", DEFAULT_GREP_TIMEOUT)
                return results, True
            logger.warning("ripgrep timed out after %ds with no output; using Python grep fallback", DEFAULT_GREP_TIMEOUT)
            return None, False

        if truncated:

            return results, True


        if proc.returncode not in (0, 1):
            logger.warning("ripgrep exited %d (stderr=%r); using Python grep fallback", proc.returncode, stderr.strip()[:500])
            return None, False

        return results, truncated

    def _parse_rg_match(  # noqa: PLR0911
        self,
        line: str,
        base_full: Path,
        base_resolved: Path,
    ) -> tuple[str, int, str] | None:

        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            return None
        data_type = data.get("type")
        if data_type == "error":


            logger.debug("ripgrep per-file error frame: %s", data.get("data"))
            return None
        if data_type != "match":
            return None
        pdata = data.get("data", {})
        ftext = pdata.get("path", {}).get("text")
        if not ftext:
            return None


        raw = Path(ftext)
        p = raw if raw.is_absolute() else (base_full / raw)


        try:
            p.resolve().relative_to(base_resolved)
        except (ValueError, OSError):
            logger.warning(
                "Skipping ripgrep result outside search root: path=%s root=%s",
                p,
                base_full,
            )
            return None
        if self.virtual_mode:
            try:
                virt = self._to_virtual_path(p)
            except ValueError:
                logger.debug("Skipping grep result outside root: %s", p)
                return None
            except (OSError, RuntimeError):
                logger.warning("Could not resolve grep result path: %s", p, exc_info=True)
                return None
        else:
            virt = str(p)
        ln = pdata.get("line_number")
        if ln is None:
            return None
        lt = pdata.get("lines", {}).get("text", "").rstrip("\n")
        return virt, int(ln), lt

    @staticmethod
    def _drain_ripgrep_stderr(proc: "subprocess.Popen[str]", chunks: list[str]) -> None:

        remaining = _RIPGREP_STDERR_CAPTURE_LIMIT
        try:
            assert proc.stderr is not None  # noqa: S101
            while chunk := proc.stderr.read(_RIPGREP_STDERR_READ_SIZE):
                if remaining > 0:
                    captured = chunk[:remaining]
                    chunks.append(captured)
                    remaining -= len(captured)
        except (OSError, ValueError):
            logger.debug("Failed to read ripgrep stderr", exc_info=True)

    @staticmethod
    def _reap_ripgrep(proc: "subprocess.Popen[str]") -> None:

        if proc.stdout is not None:
            proc.stdout.close()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:


                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                logger.warning("ripgrep did not exit after SIGKILL; abandoning process handle")

    def _python_search(  # noqa: C901, PLR0912, PLR0915
        self,
        pattern: str,
        base_full: Path,
        include_glob: str | None,
        *,
        max_count: int | None = None,
        timeout: int = DEFAULT_GREP_TIMEOUT,
    ) -> tuple[dict[str, list[tuple[int, str]]], bool, str | None]:

        deadline = time.monotonic() + timeout
        glob_matcher = compile_grep_include_glob(include_glob) if include_glob else None
        total = 0

        results: dict[str, list[tuple[int, str]]] = {}
        file_errors: list[str] = []
        root = base_full if base_full.is_dir() else base_full.parent

        def _log_timeout() -> None:
            logger.warning(
                "Grep of '%s' timed out after %ss with %d matching file(s); returning partial results",
                self._display_path(base_full),
                timeout,
                len(results),
            )

        def _file_errors_msg() -> str | None:
            if not file_errors:
                return None
            return "One or more files could not be fully searched:\n" + "\n".join(file_errors)

        def _safe_detail(exc: Exception) -> str:


            if isinstance(exc, OSError):
                detail = exc.strerror
            else:
                detail = getattr(exc, "reason", None)
                if detail is None and not self.virtual_mode:
                    detail = str(exc)
            return f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__

        try:
            for fp in root.rglob("*"):
                if time.monotonic() > deadline:
                    _log_timeout()
                    return results, True, None
                try:
                    if not fp.is_file():
                        continue
                except (PermissionError, OSError, RuntimeError):
                    continue
                if glob_matcher is not None:
                    rel_path = fp.relative_to(root).as_posix()
                    if not glob_matcher(rel_path):
                        continue
                try:
                    if fp.stat().st_size > self.max_file_size_bytes:
                        continue
                except (OSError, RuntimeError):
                    continue


                scanned_lines = 0
                try:
                    if self.virtual_mode:
                        try:
                            virt_path = self._to_virtual_path(fp)
                        except ValueError:
                            logger.debug("Skipping grep result outside root: %s", fp)
                            continue
                        except (OSError, RuntimeError):
                            logger.warning("Could not resolve grep result path: %s", fp, exc_info=True)
                            continue
                    else:
                        virt_path = str(fp)
                    with fp.open(encoding="utf-8", errors="strict") as handle:
                        for line_num, raw_line in enumerate(handle, 1):
                            scanned_lines = line_num
                            if line_num % 2048 == 0 and time.monotonic() > deadline:
                                _log_timeout()
                                return results, True, None
                            if pattern not in raw_line:
                                continue
                            if max_count is not None and total >= max_count:


                                return results, True, _file_errors_msg()
                            line = raw_line.rstrip("\n")
                            results.setdefault(virt_path, []).append((line_num, line))
                            total += 1
                except UnicodeDecodeError as e:


                    if scanned_lines > 0 or virt_path in results:
                        file_errors.append(f"- {virt_path}: {_safe_detail(e)}")
                    else:
                        logger.debug("Skipping undecodable file in grep fallback: %s", fp)
                    continue
                except (OSError, RuntimeError) as e:


                    file_errors.append(f"- {virt_path}: {_safe_detail(e)}")
                    logger.debug("Could not fully read %s in grep fallback", fp, exc_info=True)
                    continue
        except (OSError, RuntimeError) as e:


            msg = f"Grep of '{self._display_path(base_full)}' aborted after {len(results)} matching file(s): {_safe_detail(e)}"
            logger.warning("%s", msg, exc_info=True)
            return results, False, msg

        return results, False, _file_errors_msg()

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:  # noqa: C901, PLR0912, PLR0915

        if pattern.startswith("/"):
            pattern = pattern.lstrip("/")

        if self.virtual_mode and ".." in Path(pattern).parts:
            msg = "Path traversal not allowed in glob pattern"
            raise ValueError(msg)

        try:
            search_path = self.cwd if path is None or path == "/" else self._resolve_path(path)
            if not search_path.exists() or not search_path.is_dir():
                return GlobResult(matches=[])
        except (OSError, RuntimeError) as e:
            display_path = path if path is not None else "<default>"
            return GlobResult(error=f"Error globbing path '{display_path}': {e}", matches=[])


        deadline = time.monotonic() + _DEFAULT_GLOB_TIMEOUT
        truncated = False
        results: list[FileInfo] = []


        try:


            matches_pattern = compile_recursive_glob(pattern)
            for matched_path in search_path.rglob("*"):
                if time.monotonic() > deadline:
                    logger.warning(
                        "Glob of '%s' timed out after %ss with %d match(es); returning partial results",
                        path if path is not None else "<default>",
                        _DEFAULT_GLOB_TIMEOUT,
                        len(results),
                    )
                    truncated = True
                    break
                try:
                    rel_path = matched_path.relative_to(search_path).as_posix()
                except ValueError:
                    continue
                if not matches_pattern(rel_path):
                    continue
                try:
                    is_file = matched_path.is_file()
                except (PermissionError, OSError, RuntimeError):
                    continue
                if not is_file:
                    continue
                if self.virtual_mode:
                    try:
                        matched_path.resolve().relative_to(self.cwd)
                    except (OSError, RuntimeError, ValueError):
                        continue
                abs_path = str(matched_path)
                if not self.virtual_mode:
                    try:
                        st = matched_path.stat()
                        results.append(
                            {
                                "path": abs_path,
                                "is_dir": False,
                                "size": int(st.st_size),
                                "modified_at": datetime.fromtimestamp(st.st_mtime).isoformat(),  # noqa: DTZ006
                            }
                        )
                    except OSError:
                        results.append({"path": abs_path, "is_dir": False})
                else:

                    try:
                        virt = self._to_virtual_path(matched_path)
                    except ValueError:
                        logger.debug("Skipping glob result outside root: %s", matched_path)
                        continue
                    except (OSError, RuntimeError):
                        logger.warning("Could not resolve glob result path: %s", matched_path, exc_info=True)
                        continue
                    try:
                        st = matched_path.stat()
                        results.append(
                            {
                                "path": virt,
                                "is_dir": False,
                                "size": int(st.st_size),
                                "modified_at": datetime.fromtimestamp(st.st_mtime).isoformat(),  # noqa: DTZ006
                            }
                        )
                    except OSError:
                        results.append({"path": virt, "is_dir": False})
        except (OSError, RuntimeError, ValueError) as e:


            display_path = path if path is not None else "<default>"
            msg = f"Glob of '{display_path}' aborted partway: {e}"
            logger.warning("%s", msg, exc_info=True)
            results.sort(key=lambda x: x.get("path", ""))
            return GlobResult(error=msg, matches=results)

        results.sort(key=lambda x: x.get("path", ""))
        return GlobResult(matches=results, truncated=truncated)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:

        responses: list[FileUploadResponse] = []
        for path, content in files:
            try:
                resolved_path = self._resolve_path(path)


                resolved_path.parent.mkdir(parents=True, exist_ok=True)

                flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                if hasattr(os, "O_NOFOLLOW"):
                    flags |= os.O_NOFOLLOW
                fd = os.open(resolved_path, flags, 0o644)
                with os.fdopen(fd, "wb") as f:
                    f.write(content)

                responses.append(FileUploadResponse(path=path, error=None))
            except Exception as exc:
                error = _map_exception_to_standard_error(exc)
                if error is None:
                    raise
                responses.append(FileUploadResponse(path=path, error=error))

        return responses

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:

        responses: list[FileDownloadResponse] = []
        for path in paths:
            try:
                resolved_path = self._resolve_path(path)
                if resolved_path.is_dir():
                    responses.append(FileDownloadResponse(path=path, content=None, error=IS_DIRECTORY))
                    continue


                fd = os.open(resolved_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
                with os.fdopen(fd, "rb") as f:
                    content = f.read()
                responses.append(FileDownloadResponse(path=path, content=content, error=None))
            except Exception as exc:
                error = _map_exception_to_standard_error(exc)
                if error is None:
                    raise
                responses.append(FileDownloadResponse(path=path, content=None, error=error))
        return responses


def _map_exception_to_standard_error(exc: Exception) -> FileOperationError | None:

    error: FileOperationError | None = None
    if isinstance(exc, FileNotFoundError):
        error = FILE_NOT_FOUND
    elif _is_symlink_loop_error(exc):
        error = INVALID_PATH
    elif isinstance(exc, PermissionError):
        error = PERMISSION_DENIED
    elif isinstance(exc, IsADirectoryError):
        error = IS_DIRECTORY
    elif isinstance(exc, (NotADirectoryError, FileExistsError, ValueError)):
        error = INVALID_PATH
    return error


_WIN32_ERROR_CANT_RESOLVE_FILENAME = 1921


def _is_eloop_oserror(exc: BaseException | None) -> bool:

    return isinstance(exc, OSError) and (exc.errno == errno.ELOOP or getattr(exc, "winerror", None) == _WIN32_ERROR_CANT_RESOLVE_FILENAME)


def _is_symlink_loop_error(exc: Exception) -> bool:

    if _is_eloop_oserror(exc):
        return True


    return isinstance(exc, RuntimeError) and any(_is_eloop_oserror(chained) for chained in (exc.__cause__, exc.__context__))


def _raise_if_symlink_loop(path: Path) -> None:

    if not path.is_symlink():
        return
    try:
        path.stat()
    except OSError as exc:
        if _is_eloop_oserror(exc):
            raise
