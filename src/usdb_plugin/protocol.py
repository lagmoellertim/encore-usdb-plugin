"""Generated protocol types from Encore OpenRPC document (doc-33 part 8).

DO NOT EDIT DIRECTLY. Generated with scripts/gen_protocol.py.
"""

from __future__ import annotations

from typing import Any, NotRequired, TypedDict


class AppInfo(TypedDict):
    name: str
    version: str


class DownloadParams(TypedDict):
    resultId: str
    stagingDir: str


class DownloadResult(TypedDict):
    notes: str


class DownloadStep(TypedDict):
    id: str
    name: str


class LogParams(TypedDict):
    level: str
    message: str


class OptionsApplyParams(TypedDict):
    options: Any


class PlatformInfo(TypedDict):
    arch: str
    os: str


class PluginReadiness(TypedDict):
    action: NotRequired[str]
    message: NotRequired[str]
    progress: NotRequired[float]
    ready: bool


class PluginTools(TypedDict):
    ffmpeg: NotRequired[str]


type RequestId = int | str


class SearchParams(TypedDict):
    cursor: NotRequired[str]
    decade: NotRequired[int]
    genre: NotRequired[str]
    language: NotRequired[str]
    limit: int
    query: NotRequired[str]
    sort: NotRequired[str]


class ShutdownParams(TypedDict):
    pass


class SourceResult(TypedDict):
    addedAt: NotRequired[str]
    artist: str
    cover: NotRequired[str]
    creator: NotRequired[str]
    duet: NotRequired[bool]
    durationMs: NotRequired[int]
    edition: NotRequired[str]
    genre: NotRequired[str]
    goldenNotes: NotRequired[bool]
    hasVideo: NotRequired[bool]
    id: str
    languages: NotRequired[list[str]]
    preview: NotRequired[str]
    rating: NotRequired[float]
    title: str
    views: NotRequired[int]
    year: NotRequired[int]


class CancelParams(TypedDict):
    id: RequestId


class DownloadProgressParams(TypedDict):
    fraction: NotRequired[float]
    overall: NotRequired[float]
    requestId: RequestId
    step: DownloadStep


class InitializeParams(TypedDict):
    api: int
    app: AppInfo
    cacheDir: str
    dataDir: str
    locale: str
    options: Any
    platform: PlatformInfo
    pluginDir: str
    tools: NotRequired[PluginTools]


class InitializeResult(TypedDict):
    api: int
    readiness: NotRequired[PluginReadiness]


class SearchResult(TypedDict):
    nextCursor: NotRequired[str]
    results: list[SourceResult]
    total: NotRequired[int]
