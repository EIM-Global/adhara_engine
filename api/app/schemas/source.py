"""Schemas for pushing source code and one-call app deploys."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

Runtime = Literal["python", "node", "static", "shell"]


class SourceFileIn(BaseModel):
    path: str = Field(..., description="Relative path, e.g. 'app.py' or 'src/index.js'")
    content: str = Field("", description="File contents (utf-8 text, or base64 if encoding=base64)")
    encoding: Literal["utf-8", "base64"] = "utf-8"
    executable: bool = False


class SourcePushFiles(BaseModel):
    """Push source as a list of files (no archive needed)."""

    files: list[SourceFileIn] = Field(..., min_length=1)
    runtime: Runtime | None = Field(
        None, description="Generate a Dockerfile for this runtime when the files include none"
    )
    start_command: str | None = Field(None, description="Command the generated Dockerfile runs")
    deploy: bool = Field(True, description="Start a build+deploy pipeline right away")


class SourceUploadResponse(BaseModel):
    id: uuid.UUID
    site_id: uuid.UUID | None
    digest: str
    size_bytes: int
    file_count: int
    created_at: datetime
    created_by: str | None

    model_config = {"from_attributes": True}


class SourcePushResponse(BaseModel):
    upload: SourceUploadResponse
    dockerfile_generated: bool
    pipeline_run_id: uuid.UUID | None = None
    message: str


class SourceFileOut(BaseModel):
    path: str
    size: int
    encoding: Literal["utf-8", "base64"] | None  # None = content omitted (too large)
    content: str | None


class SourceFilesResponse(BaseModel):
    upload_id: uuid.UUID
    digest: str
    files: list[SourceFileOut]


class AppUpsert(BaseModel):
    """Create or update a site from files or a registry image and deploy it — one call."""

    name: str | None = Field(None, description="Display name (defaults to the slug)")
    files: list[SourceFileIn] | None = Field(None, min_length=1, description="Source to build")
    image: str | None = Field(
        None, description="Registry image to run instead, e.g. ghcr.io/org/app:1.2 (pulled on every deploy)"
    )
    runtime: Runtime | None = None
    start_command: str | None = None
    container_port: int = Field(8080, description="Port the program listens on ($PORT is set to it)")
    health_check_path: str = "/"
    env: dict[str, str] | None = Field(None, description="Runtime env vars to set (merged)")
    deploy: bool = True

    @model_validator(mode="after")
    def _one_source(self):
        if bool(self.files) == bool(self.image):
            raise ValueError("Give exactly one of files or image")
        if self.image and (self.runtime or self.start_command):
            raise ValueError("runtime/start_command apply to files, not image")
        return self


class AppUpsertResponse(BaseModel):
    site_id: uuid.UUID
    slug: str
    created: bool
    source_type: str = "upload"
    image: str | None = None
    upload: SourceUploadResponse | None = None
    dockerfile_generated: bool = False
    pipeline_run_id: uuid.UUID | None = None
    hostname: str
    url: str | None = None
    host_port: int | None
