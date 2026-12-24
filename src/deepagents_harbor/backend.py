from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from deepagents.backends.protocol import (
    FILE_NOT_FOUND,
    IS_DIRECTORY,
    ExecuteResponse,
    FileDownloadResponse,
    FileUploadResponse,
)
from deepagents.backends.sandbox import BaseSandbox

if TYPE_CHECKING:
    from harbor.environments.base import BaseEnvironment


class HarborSandboxBackend(BaseSandbox):


    def __init__(
        self,
        environment: BaseEnvironment,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
        default_timeout_sec: int = 600,
    ) -> None:
        self._env = environment


        self._loop = loop
        self._default_timeout_sec = default_timeout_sec

    @property
    def id(self) -> str:
        return f"harbor-{self._env.session_id}"

    @property
    def environment_name(self) -> str:
        return self._env.environment_name

    @property
    def session_id(self) -> str:
        return self._env.session_id


    async def aexecute(
        self, command: str, *, timeout: int | None = None
    ) -> ExecuteResponse:
        result = await self._env.exec(
            command, timeout_sec=timeout or self._default_timeout_sec
        )
        return ExecuteResponse(


            output=(result.stdout or "") + (result.stderr or ""),
            exit_code=result.return_code,
            truncated=False,
        )

    async def aupload_files(
        self, files: list[tuple[str, bytes]]
    ) -> list[FileUploadResponse]:
        responses: list[FileUploadResponse] = []
        for remote_path, content in files:

            with tempfile.NamedTemporaryFile(delete=False) as tmp:
                tmp.write(content)
                tmp_path = Path(tmp.name)
            try:
                await self._env.upload_file(tmp_path, remote_path)
                responses.append(FileUploadResponse(path=remote_path, error=None))
            except Exception:
                responses.append(
                    FileUploadResponse(path=remote_path, error=FILE_NOT_FOUND)
                )
            finally:
                tmp_path.unlink(missing_ok=True)
        return responses

    async def adownload_files(
        self, paths: list[str]
    ) -> list[FileDownloadResponse]:
        responses: list[FileDownloadResponse] = []
        for remote_path in paths:
            with tempfile.NamedTemporaryFile(delete=False) as tmp:
                tmp_path = Path(tmp.name)
            try:
                await self._env.download_file(remote_path, tmp_path)
                responses.append(
                    FileDownloadResponse(
                        path=remote_path, content=tmp_path.read_bytes(), error=None
                    )
                )
            except Exception as exc:
                error = IS_DIRECTORY if "dir" in str(exc).lower() else FILE_NOT_FOUND
                responses.append(
                    FileDownloadResponse(path=remote_path, content=None, error=error)
                )
            finally:
                tmp_path.unlink(missing_ok=True)
        return responses


    def _run_sync(self, coro):  # noqa: ANN001, ANN202
        if self._loop is None:
            msg = "HarborSandboxBackend sync API used without a captured event loop"
            raise RuntimeError(msg)
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result()

    def execute(
        self, command: str, *, timeout: int | None = None
    ) -> ExecuteResponse:
        return self._run_sync(self.aexecute(command, timeout=timeout))

    def upload_files(
        self, files: list[tuple[str, bytes]]
    ) -> list[FileUploadResponse]:
        return self._run_sync(self.aupload_files(files))

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        return self._run_sync(self.adownload_files(paths))
