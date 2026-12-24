from collections import defaultdict
from collections.abc import Sequence
from typing import cast

from deepagents.backends.protocol import (
    BackendProtocol,
    DeleteResult,
    EditResult,
    ExecuteResponse,
    FileDownloadResponse,
    FileInfo,
    FileUploadResponse,
    GlobResult,
    GrepMatch,
    GrepResult,
    LsResult,
    ReadResult,
    SandboxBackendProtocol,
    WriteResult,
    _apply_grep_max_count,
    _method_accepts_max_count,
    execute_accepts_timeout,
)
from deepagents.backends.state import StateBackend

_DELETE_UNSUPPORTED_ERROR = "Error: deletion is not supported for '{file_path}'."


def _remap_grep_path(m: GrepMatch, route_prefix: str) -> GrepMatch:

    return cast(
        "GrepMatch",
        {
            **m,
            "path": f"{route_prefix[:-1]}{m['path']}",
        },
    )


def _remaining_grep_budget(max_count: int | None, collected: int) -> int | None:

    if max_count is None:
        return None
    return max(max_count - collected, 0)


def _strip_route_from_pattern(pattern: str, route_prefix: str) -> str:

    bare_pattern = pattern.lstrip("/")
    bare_prefix = route_prefix.strip("/") + "/"
    if bare_pattern.startswith(bare_prefix):
        return bare_pattern[len(bare_prefix) :]
    return pattern


def _remap_file_info_path(fi: FileInfo, route_prefix: str) -> FileInfo:

    return cast(
        "FileInfo",
        {
            **fi,
            "path": f"{route_prefix[:-1]}{fi['path']}",
        },
    )


def _glob_truncated(result: GlobResult | list[FileInfo]) -> bool:

    return result.truncated if isinstance(result, GlobResult) else False


GlobBackendResult = GlobResult | list[FileInfo]
"""Result shape accepted by composite glob merge helpers.

Composite glob supports both current `GlobResult` values and legacy
`list[FileInfo]` backend returns.
"""


def _merge_glob_results(
    default_result: GlobBackendResult,
    routed_results: Sequence[tuple[str, GlobBackendResult]],
) -> GlobResult:

    results: list[FileInfo] = []
    truncated = False

    if isinstance(default_result, GlobResult) and default_result.error:
        return default_result
    default_matches = default_result.matches if isinstance(default_result, GlobResult) else default_result
    results.extend(default_matches or [])
    truncated = truncated or _glob_truncated(default_result)

    for route_prefix, sub_result in routed_results:
        if isinstance(sub_result, GlobResult) and sub_result.error:
            return sub_result
        sub_matches = sub_result.matches if isinstance(sub_result, GlobResult) else sub_result
        results.extend(_remap_file_info_path(fi, route_prefix) for fi in (sub_matches or []))
        truncated = truncated or _glob_truncated(sub_result)

    results.sort(key=lambda x: x.get("path", ""))
    return GlobResult(matches=results, truncated=truncated)


def _route_for_path(
    *,
    default: BackendProtocol,
    sorted_routes: list[tuple[str, BackendProtocol]],
    path: str,
) -> tuple[BackendProtocol, str, str | None]:

    for route_prefix, backend in sorted_routes:
        prefix_no_slash = route_prefix.rstrip("/")
        if path == prefix_no_slash:
            return backend, "/", route_prefix


        normalized_prefix = route_prefix if route_prefix.endswith("/") else f"{route_prefix}/"
        if path.startswith(normalized_prefix):
            suffix = path[len(normalized_prefix) :]
            backend_path = f"/{suffix}" if suffix else "/"
            return backend, backend_path, route_prefix
    return default, path, None


class CompositeBackend(BackendProtocol):


    def __init__(
        self,
        default: BackendProtocol | StateBackend,
        routes: dict[str, BackendProtocol],
        *,
        artifacts_root: str = "/",
    ) -> None:


        self.default = default


        self.routes = routes


        self.sorted_routes = sorted(routes.items(), key=lambda x: len(x[0]), reverse=True)

        self.artifacts_root = artifacts_root

    def _get_backend_and_key(self, key: str) -> tuple[BackendProtocol, str]:
        backend, stripped_key, _route_prefix = _route_for_path(
            default=self.default,
            sorted_routes=self.sorted_routes,
            path=key,
        )
        return backend, stripped_key

    @staticmethod
    def _coerce_ls_result(raw: LsResult | list[FileInfo]) -> LsResult:

        if isinstance(raw, LsResult):
            return raw
        return LsResult(entries=raw)

    def ls(self, path: str) -> LsResult:

        backend, backend_path, route_prefix = _route_for_path(
            default=self.default,
            sorted_routes=self.sorted_routes,
            path=path,
        )
        if route_prefix is not None:
            ls_result = self._coerce_ls_result(backend.ls(backend_path))
            if ls_result.error:
                return ls_result
            return LsResult(entries=[_remap_file_info_path(fi, route_prefix) for fi in (ls_result.entries or [])])


        if path == "/":
            results: list[FileInfo] = []
            default_result = self._coerce_ls_result(self.default.ls(path))
            if default_result.error:
                return default_result
            results.extend(default_result.entries or [])
            for route_prefix, _backend in self.sorted_routes:

                results.append(
                    FileInfo(
                        path=route_prefix,
                        is_dir=True,
                        size=0,
                        modified_at="",
                    )
                )

            results.sort(key=lambda x: x.get("path", ""))
            return LsResult(entries=results)


        return self._coerce_ls_result(self.default.ls(path))

    async def als(self, path: str) -> LsResult:

        backend, backend_path, route_prefix = _route_for_path(
            default=self.default,
            sorted_routes=self.sorted_routes,
            path=path,
        )
        if route_prefix is not None:
            ls_result = self._coerce_ls_result(await backend.als(backend_path))
            if ls_result.error:
                return ls_result
            return LsResult(entries=[_remap_file_info_path(fi, route_prefix) for fi in (ls_result.entries or [])])


        if path == "/":
            results: list[FileInfo] = []
            default_result = self._coerce_ls_result(await self.default.als(path))
            if default_result.error:
                return default_result
            results.extend(default_result.entries or [])
            for route_prefix, _backend in self.sorted_routes:

                results.append(
                    {
                        "path": route_prefix,
                        "is_dir": True,
                        "size": 0,
                        "modified_at": "",
                    }
                )

            results.sort(key=lambda x: x.get("path", ""))
            return LsResult(entries=results)


        return self._coerce_ls_result(await self.default.als(path))

    def read(
        self,
        file_path: str,
        offset: int = 0,
        limit: int = 2000,
    ) -> ReadResult:

        backend, stripped_key = self._get_backend_and_key(file_path)
        return backend.read(stripped_key, offset=offset, limit=limit)

    async def aread(
        self,
        file_path: str,
        offset: int = 0,
        limit: int = 2000,
    ) -> ReadResult:

        backend, stripped_key = self._get_backend_and_key(file_path)
        return await backend.aread(stripped_key, offset=offset, limit=limit)

    @staticmethod
    def _coerce_grep_result(raw: GrepResult | list[GrepMatch] | str) -> GrepResult:

        if isinstance(raw, GrepResult):
            return raw
        if isinstance(raw, str):
            return GrepResult(error=raw)
        return GrepResult(matches=raw)

    def _grep_backend(
        self,
        backend: BackendProtocol,
        pattern: str,
        path: str | None,
        glob: str | None,
        max_count: int | None,
    ) -> GrepResult:

        if _method_accepts_max_count(type(backend), "grep"):
            raw = backend.grep(pattern, path, glob, max_count=max_count)
        else:
            raw = backend.grep(pattern, path, glob)
        return _apply_grep_max_count(self._coerce_grep_result(raw), max_count)

    async def _agrep_backend(
        self,
        backend: BackendProtocol,
        pattern: str,
        path: str | None,
        glob: str | None,
        max_count: int | None,
    ) -> GrepResult:

        if _method_accepts_max_count(type(backend), "agrep"):
            raw = await backend.agrep(pattern, path, glob, max_count=max_count)
        else:
            raw = await backend.agrep(pattern, path, glob)
        return _apply_grep_max_count(self._coerce_grep_result(raw), max_count)

    def grep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
    ) -> GrepResult:

        if path is not None:
            backend, backend_path, route_prefix = _route_for_path(
                default=self.default,
                sorted_routes=self.sorted_routes,
                path=path,
            )
            if route_prefix is not None:
                grep_result = self._grep_backend(backend, pattern, backend_path, glob, max_count)
                if grep_result.error:
                    return grep_result
                return GrepResult(
                    matches=[_remap_grep_path(m, route_prefix) for m in (grep_result.matches or [])],
                    truncated=grep_result.truncated,
                )


        if path is None or path == "/":
            all_matches: list[GrepMatch] = []
            truncated = False
            default_result = self._grep_backend(self.default, pattern, path, glob, max_count)
            if default_result.error:
                return default_result
            all_matches.extend(default_result.matches or [])
            truncated = truncated or default_result.truncated

            for route_prefix, backend in self.routes.items():
                remaining = _remaining_grep_budget(max_count, len(all_matches))
                if remaining == 0:

                    truncated = True
                    break
                grep_result = self._grep_backend(backend, pattern, "/", glob, remaining)
                if grep_result.error:
                    return grep_result
                all_matches.extend(_remap_grep_path(m, route_prefix) for m in (grep_result.matches or []))
                truncated = truncated or grep_result.truncated


            if max_count is not None and len(all_matches) > max_count:
                all_matches = all_matches[:max_count]
                truncated = True
            return GrepResult(matches=all_matches, truncated=truncated)

        return self._grep_backend(self.default, pattern, path, glob, max_count)

    async def agrep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
    ) -> GrepResult:

        if path is not None:
            backend, backend_path, route_prefix = _route_for_path(
                default=self.default,
                sorted_routes=self.sorted_routes,
                path=path,
            )
            if route_prefix is not None:
                grep_result = await self._agrep_backend(backend, pattern, backend_path, glob, max_count)
                if grep_result.error:
                    return grep_result
                return GrepResult(
                    matches=[_remap_grep_path(m, route_prefix) for m in (grep_result.matches or [])],
                    truncated=grep_result.truncated,
                )


        if path is None or path == "/":
            all_matches: list[GrepMatch] = []
            truncated = False
            default_result = await self._agrep_backend(self.default, pattern, path, glob, max_count)
            if default_result.error:
                return default_result
            all_matches.extend(default_result.matches or [])
            truncated = truncated or default_result.truncated

            for route_prefix, backend in self.routes.items():
                remaining = _remaining_grep_budget(max_count, len(all_matches))
                if remaining == 0:

                    truncated = True
                    break
                grep_result = await self._agrep_backend(backend, pattern, "/", glob, remaining)
                if grep_result.error:
                    return grep_result
                all_matches.extend(_remap_grep_path(m, route_prefix) for m in (grep_result.matches or []))
                truncated = truncated or grep_result.truncated


            if max_count is not None and len(all_matches) > max_count:
                all_matches = all_matches[:max_count]
                truncated = True
            return GrepResult(matches=all_matches, truncated=truncated)

        return await self._agrep_backend(self.default, pattern, path, glob, max_count)

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:

        if path is not None:
            backend, backend_path, route_prefix = _route_for_path(
                default=self.default,
                sorted_routes=self.sorted_routes,
                path=path,
            )
            if route_prefix is not None:
                glob_result = backend.glob(pattern, backend_path)
                matches = glob_result.matches if isinstance(glob_result, GlobResult) else glob_result
                if isinstance(glob_result, GlobResult) and glob_result.error:
                    return glob_result
                return GlobResult(
                    matches=[_remap_file_info_path(fi, route_prefix) for fi in (matches or [])],
                    truncated=_glob_truncated(glob_result),
                )


        if path is None or path == "/":
            default_result = self.default.glob(pattern, path)
            if isinstance(default_result, GlobResult) and default_result.error:
                return _merge_glob_results(default_result, ())

            routed_results: list[tuple[str, GlobBackendResult]] = []
            for route_prefix, backend in self.routes.items():
                sub_result = backend.glob(_strip_route_from_pattern(pattern, route_prefix), "/")
                routed_results.append((route_prefix, sub_result))
                if isinstance(sub_result, GlobResult) and sub_result.error:
                    return _merge_glob_results(default_result, routed_results)

            return _merge_glob_results(default_result, routed_results)

        return self.default.glob(pattern, path)

    async def aglob(self, pattern: str, path: str | None = None) -> GlobResult:

        if path is not None:
            backend, backend_path, route_prefix = _route_for_path(
                default=self.default,
                sorted_routes=self.sorted_routes,
                path=path,
            )
            if route_prefix is not None:
                glob_result = await backend.aglob(pattern, backend_path)
                matches = glob_result.matches if isinstance(glob_result, GlobResult) else glob_result
                if isinstance(glob_result, GlobResult) and glob_result.error:
                    return glob_result
                return GlobResult(
                    matches=[_remap_file_info_path(fi, route_prefix) for fi in (matches or [])],
                    truncated=_glob_truncated(glob_result),
                )


        if path is None or path == "/":
            default_result = await self.default.aglob(pattern, path)
            if isinstance(default_result, GlobResult) and default_result.error:
                return _merge_glob_results(default_result, ())

            routed_results: list[tuple[str, GlobBackendResult]] = []
            for route_prefix, backend in self.routes.items():
                sub_result = await backend.aglob(_strip_route_from_pattern(pattern, route_prefix), "/")
                routed_results.append((route_prefix, sub_result))
                if isinstance(sub_result, GlobResult) and sub_result.error:
                    return _merge_glob_results(default_result, routed_results)

            return _merge_glob_results(default_result, routed_results)

        return await self.default.aglob(pattern, path)

    def write(
        self,
        file_path: str,
        content: str,
    ) -> WriteResult:

        backend, stripped_key = self._get_backend_and_key(file_path)
        res = backend.write(stripped_key, content)
        if res.path is not None:
            res.path = file_path
        return res

    async def awrite(
        self,
        file_path: str,
        content: str,
    ) -> WriteResult:

        backend, stripped_key = self._get_backend_and_key(file_path)
        res = await backend.awrite(stripped_key, content)
        if res.path is not None:
            res.path = file_path
        return res

    def edit(
        self,
        file_path: str,
        old_string: str,
        new_string: str,
        replace_all: bool = False,  # noqa: FBT001, FBT002
    ) -> EditResult:

        backend, stripped_key = self._get_backend_and_key(file_path)
        res = backend.edit(stripped_key, old_string, new_string, replace_all=replace_all)
        if res.path is not None:
            res.path = file_path
        return res

    async def aedit(
        self,
        file_path: str,
        old_string: str,
        new_string: str,
        replace_all: bool = False,  # noqa: FBT001, FBT002
    ) -> EditResult:

        backend, stripped_key = self._get_backend_and_key(file_path)
        res = await backend.aedit(stripped_key, old_string, new_string, replace_all=replace_all)
        if res.path is not None:
            res.path = file_path
        return res

    def delete(self, file_path: str) -> DeleteResult:

        backend, stripped_key = self._get_backend_and_key(file_path)
        try:
            res = backend.delete(stripped_key)
        except NotImplementedError:
            return DeleteResult(error=_DELETE_UNSUPPORTED_ERROR.format(file_path=file_path))
        if res.path is not None:
            res.path = file_path
        return res

    async def adelete(self, file_path: str) -> DeleteResult:

        backend, stripped_key = self._get_backend_and_key(file_path)
        try:
            res = await backend.adelete(stripped_key)
        except NotImplementedError:
            return DeleteResult(error=_DELETE_UNSUPPORTED_ERROR.format(file_path=file_path))
        if res.path is not None:
            res.path = file_path
        return res

    def execute(
        self,
        command: str,
        *,
        timeout: int | None = None,
    ) -> ExecuteResponse:

        if isinstance(self.default, SandboxBackendProtocol):
            if timeout is not None and execute_accepts_timeout(type(self.default)):
                return self.default.execute(command, timeout=timeout)
            return self.default.execute(command)


        msg = (
            "Default backend doesn't support command execution (SandboxBackendProtocol). "
            "To enable execution, provide a default backend that implements SandboxBackendProtocol."
        )
        raise NotImplementedError(msg)

    async def aexecute(
        self,
        command: str,
        *,


        timeout: int | None = None,  # noqa: ASYNC109
    ) -> ExecuteResponse:

        if isinstance(self.default, SandboxBackendProtocol):
            if timeout is not None and execute_accepts_timeout(type(self.default)):
                return await self.default.aexecute(command, timeout=timeout)
            return await self.default.aexecute(command)


        msg = (
            "Default backend doesn't support command execution (SandboxBackendProtocol). "
            "To enable execution, provide a default backend that implements SandboxBackendProtocol."
        )
        raise NotImplementedError(msg)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:


        results: list[FileUploadResponse | None] = [None] * len(files)


        backend_batches: dict[BackendProtocol, list[tuple[int, str, bytes]]] = defaultdict(list)

        for idx, (path, content) in enumerate(files):
            backend, stripped_path = self._get_backend_and_key(path)
            backend_batches[backend].append((idx, stripped_path, content))


        for backend, batch in backend_batches.items():

            indices, stripped_paths, contents = zip(*batch, strict=False)
            batch_files = list(zip(stripped_paths, contents, strict=False))


            batch_responses = backend.upload_files(batch_files)


            for i, orig_idx in enumerate(indices):
                results[orig_idx] = FileUploadResponse(
                    path=files[orig_idx][0],
                    error=batch_responses[i].error if i < len(batch_responses) else None,
                )

        return cast("list[FileUploadResponse]", results)

    async def aupload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:


        results: list[FileUploadResponse | None] = [None] * len(files)


        backend_batches: dict[BackendProtocol, list[tuple[int, str, bytes]]] = defaultdict(list)

        for idx, (path, content) in enumerate(files):
            backend, stripped_path = self._get_backend_and_key(path)
            backend_batches[backend].append((idx, stripped_path, content))


        for backend, batch in backend_batches.items():

            indices, stripped_paths, contents = zip(*batch, strict=False)
            batch_files = list(zip(stripped_paths, contents, strict=False))


            batch_responses = await backend.aupload_files(batch_files)


            for i, orig_idx in enumerate(indices):
                results[orig_idx] = FileUploadResponse(
                    path=files[orig_idx][0],
                    error=batch_responses[i].error if i < len(batch_responses) else None,
                )

        return cast("list[FileUploadResponse]", results)

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:


        results: list[FileDownloadResponse | None] = [None] * len(paths)

        backend_batches: dict[BackendProtocol, list[tuple[int, str]]] = defaultdict(list)

        for idx, path in enumerate(paths):
            backend, stripped_path = self._get_backend_and_key(path)
            backend_batches[backend].append((idx, stripped_path))


        for backend, batch in backend_batches.items():

            indices, stripped_paths = zip(*batch, strict=False)


            batch_responses = backend.download_files(list(stripped_paths))


            for i, orig_idx in enumerate(indices):
                results[orig_idx] = FileDownloadResponse(
                    path=paths[orig_idx],
                    content=batch_responses[i].content if i < len(batch_responses) else None,
                    error=batch_responses[i].error if i < len(batch_responses) else None,
                )

        return cast("list[FileDownloadResponse]", results)

    async def adownload_files(self, paths: list[str]) -> list[FileDownloadResponse]:


        results: list[FileDownloadResponse | None] = [None] * len(paths)

        backend_batches: dict[BackendProtocol, list[tuple[int, str]]] = defaultdict(list)

        for idx, path in enumerate(paths):
            backend, stripped_path = self._get_backend_and_key(path)
            backend_batches[backend].append((idx, stripped_path))


        for backend, batch in backend_batches.items():

            indices, stripped_paths = zip(*batch, strict=False)


            batch_responses = await backend.adownload_files(list(stripped_paths))


            for i, orig_idx in enumerate(indices):
                results[orig_idx] = FileDownloadResponse(
                    path=paths[orig_idx],
                    content=batch_responses[i].content if i < len(batch_responses) else None,
                    error=batch_responses[i].error if i < len(batch_responses) else None,
                )

        return cast("list[FileDownloadResponse]", results)
