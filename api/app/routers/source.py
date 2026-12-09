"""
Source push endpoints — deploy code without a git repo or registry.

  POST /api/v1/sites/{id}/source           — upload a tar / tar.gz / zip (multipart)
  POST /api/v1/sites/{id}/source/files     — push files as JSON
  GET  /api/v1/sites/{id}/source           — list stored uploads
  GET  /api/v1/sites/{id}/source/files     — read the deployed (or a given) upload's files
  PUT  /api/v1/workspaces/{id}/apps/{slug} — create-or-update a site from files and deploy

Pushing source switches the site to source_type "upload". Each push is stored
(the newest few per site are kept) and deployed through the normal pipeline,
so it shows up in pipeline history and can be rolled back.
"""

import base64
import re
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy.orm import Session

from app.core.auth import require_auth
from app.core.authorize import authorize
from app.core.database import get_db
from app.core.permissions import Permission
from app.models.site import Site
from app.models.source_upload import SourceUpload
from app.models.workspace import Workspace
from app.schemas.source import (
    AppUpsert,
    AppUpsertResponse,
    SourceFileOut,
    SourceFilesResponse,
    SourcePushFiles,
    SourcePushResponse,
    SourceUploadResponse,
)
from app.core import hostnames
from app.services import pipeline_queue, registry_auth, source_uploads
from app.services.source_uploads import UploadError

router = APIRouter(tags=["source"])

READ_FILE_LIMIT = 256 * 1024  # larger files are listed without content


def _get_site(db: Session, site_id: uuid.UUID) -> Site:
    site = db.query(Site).filter(Site.id == site_id).first()
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")
    return site


async def _accept(
    db: Session,
    site: Site,
    user: dict,
    files: list[source_uploads.SourceFile],
    *,
    runtime: str | None,
    start_command: str | None,
    deploy: bool,
) -> tuple[SourceUpload, bool, uuid.UUID | None]:
    """Store files for a site, point the site at them, optionally deploy."""
    dockerfile_path = site.dockerfile_path or "Dockerfile"
    try:
        previous = None
        if not runtime and site.source_type == "upload":
            previous = source_uploads.previous_generated_dockerfile(db, site.id, dockerfile_path)
        files, generated = source_uploads.apply_runtime(
            files,
            runtime,
            port=site.container_port,
            start_command=start_command,
            dockerfile_path=dockerfile_path,
            previous_dockerfile=previous,
        )
        upload = source_uploads.store(
            db,
            files,
            tenant_id=site.tenant_id,
            workspace_id=site.workspace_id,
            site_id=site.id,
            created_by=user.get("sub"),
        )
    except UploadError as e:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(e))

    site.source_type = "upload"
    site.source_url = upload.ref
    db.commit()
    db.refresh(upload)

    run_id = None
    if deploy:
        run = await pipeline_queue.start_pipeline(db, site, user, git_ref=upload.ref)
        run_id = run.id
    return upload, generated, run_id


def _push_response(upload, generated, run_id) -> SourcePushResponse:
    return SourcePushResponse(
        upload=SourceUploadResponse.model_validate(upload),
        dockerfile_generated=generated,
        pipeline_run_id=run_id,
        message=(
            f"Source stored ({upload.file_count} files). "
            + (f"Deploying: GET /api/v1/pipelines/{run_id}" if run_id else "Not deployed (deploy=false).")
        ),
    )


async def _authorize_push(user, site_id, site, db):
    await authorize(user, Permission.SITE_DEPLOY, "site", site_id, db)
    if site.source_type != "upload":
        # Switching a git/image site to pushed source changes its configuration.
        await authorize(user, Permission.SITE_UPDATE, "site", site_id, db)


@router.post("/api/v1/sites/{site_id}/source", response_model=SourcePushResponse, status_code=201)
async def push_source_archive(
    site_id: uuid.UUID,
    archive: UploadFile = File(..., description="tar, tar.gz or zip of the source tree"),
    runtime: str | None = Form(None),
    start_command: str | None = Form(None),
    deploy: bool = Form(True),
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Upload a source archive and (by default) build and deploy it."""
    site = _get_site(db, site_id)
    await _authorize_push(user, site_id, site, db)

    raw = await archive.read(source_uploads.MAX_ARCHIVE_BYTES + 1)
    try:
        files = source_uploads.files_from_archive(raw)
    except UploadError as e:
        raise HTTPException(status_code=422, detail=str(e))
    upload, generated, run_id = await _accept(
        db, site, user, files, runtime=runtime or None, start_command=start_command, deploy=deploy
    )
    return _push_response(upload, generated, run_id)


@router.post("/api/v1/sites/{site_id}/source/files", response_model=SourcePushResponse, status_code=201)
async def push_source_files(
    site_id: uuid.UUID,
    body: SourcePushFiles,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Push source as JSON files and (by default) build and deploy it.

    Send the complete source tree each time — this replaces the previous
    upload; it is not a patch.
    """
    site = _get_site(db, site_id)
    await _authorize_push(user, site_id, site, db)
    try:
        files = source_uploads.files_from_json([f.model_dump() for f in body.files])
    except UploadError as e:
        raise HTTPException(status_code=422, detail=str(e))
    upload, generated, run_id = await _accept(
        db, site, user, files, runtime=body.runtime, start_command=body.start_command, deploy=body.deploy
    )
    return _push_response(upload, generated, run_id)


@router.get("/api/v1/sites/{site_id}/source", response_model=list[SourceUploadResponse])
async def list_source_uploads(
    site_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """List stored source uploads for a site, newest first."""
    await authorize(user, Permission.SITE_VIEW, "site", site_id, db)
    return (
        db.query(SourceUpload)
        .filter(SourceUpload.site_id == site_id)
        .order_by(SourceUpload.created_at.desc())
        .all()
    )


@router.get("/api/v1/sites/{site_id}/source/files", response_model=SourceFilesResponse)
async def read_source_files(
    site_id: uuid.UUID,
    upload_id: uuid.UUID | None = None,
    path: str | None = None,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Return the files of the site's current upload (or `upload_id`).

    Lets a client read the code that is deployed, edit it, and push it back.
    Pass `path` to fetch a single file. Text files come back as utf-8, binary
    files as base64; files over 256 KB are listed without content.
    """
    await authorize(user, Permission.SITE_VIEW, "site", site_id, db)
    site = _get_site(db, site_id)
    target_id = upload_id or source_uploads.parse_ref(site.source_url)
    upload = source_uploads.get(db, target_id) if target_id else None
    if upload is None or upload.site_id != site.id:
        raise HTTPException(status_code=404, detail="No uploaded source for this site")

    out = []
    for f in source_uploads.files_from_archive(upload.archive, strip_root=False):
        if path and f.path != path:
            continue
        if len(f.data) > READ_FILE_LIMIT:
            out.append(SourceFileOut(path=f.path, size=len(f.data), encoding=None, content=None))
            continue
        try:
            out.append(SourceFileOut(path=f.path, size=len(f.data), encoding="utf-8", content=f.data.decode("utf-8")))
        except UnicodeDecodeError:
            out.append(SourceFileOut(
                path=f.path, size=len(f.data), encoding="base64",
                content=base64.b64encode(f.data).decode(),
            ))
    if path and not out:
        raise HTTPException(status_code=404, detail=f"File '{path}' not in upload")
    return SourceFilesResponse(upload_id=upload.id, digest=upload.digest, files=out)


@router.put(
    "/api/v1/workspaces/{workspace_id}/apps/{slug}",
    response_model=AppUpsertResponse,
)
async def upsert_app(
    workspace_id: uuid.UUID,
    slug: str,
    body: AppUpsert,
    db: Session = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Create (or update) a site from files and deploy it in one call.

    Idempotent by slug: calling again with changed files redeploys the same
    site. The program should listen on $PORT (= container_port).
    """
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*[a-z0-9]", slug) or len(slug) > 63:
        raise HTTPException(status_code=422, detail="slug must be lowercase letters, digits and hyphens")
    workspace = db.query(Workspace).filter(Workspace.id == workspace_id).first()
    if not workspace:
        raise HTTPException(status_code=404, detail="Workspace not found")

    site = (
        db.query(Site)
        .filter(Site.workspace_id == workspace_id, Site.slug == slug)
        .first()
    )
    created = site is None
    if created:
        await authorize(user, Permission.SITE_CREATE, "workspace", workspace_id, db)
        site = Site(
            workspace_id=workspace_id,
            tenant_id=workspace.tenant_id,
            name=body.name or slug,
            slug=slug,
            source_type="docker_registry" if body.image else "upload",
            source_url=body.image,
            container_port=body.container_port,
            health_check_path=body.health_check_path,
            dockerfile_path="Dockerfile",
            runtime_env={},
            build_env={},
        )
        db.add(site)
        db.flush()
    elif body.image:
        await authorize(user, Permission.SITE_DEPLOY, "site", site.id, db)
        if site.source_type != "docker_registry" or site.source_url != body.image:
            await authorize(user, Permission.SITE_UPDATE, "site", site.id, db)
        if body.name:
            site.name = body.name
        site.container_port = body.container_port
        site.health_check_path = body.health_check_path
    else:
        await _authorize_push(user, site.id, site, db)
        if body.name:
            site.name = body.name
        site.container_port = body.container_port
        site.health_check_path = body.health_check_path

    if body.env:
        await authorize(user, Permission.SITE_ENV, "site", site.id, db)
        site.runtime_env = {**(site.runtime_env or {}), **body.env}

    tenant_slug = workspace.tenant.slug
    hostname = hostnames.site_hostname(site.slug, workspace.slug, tenant_slug)

    if body.image:
        try:
            image = registry_auth.validate_image_ref(body.image)
        except ValueError as e:
            db.rollback()
            raise HTTPException(status_code=422, detail=str(e))
        site.source_type = "docker_registry"
        site.source_url = image
        db.commit()
        run_id = None
        if body.deploy:
            run = await pipeline_queue.start_pipeline(db, site, user, git_ref=f"image:{image}")
            run_id = run.id
        return AppUpsertResponse(
            site_id=site.id, slug=site.slug, created=created, source_type="docker_registry",
            image=image, pipeline_run_id=run_id, hostname=hostname,
            url=hostnames.site_url(site.slug, workspace.slug, tenant_slug), host_port=site.host_port,
        )

    try:
        files = source_uploads.files_from_json([f.model_dump() for f in body.files])
    except UploadError as e:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(e))

    upload, generated, run_id = await _accept(
        db, site, user, files, runtime=body.runtime, start_command=body.start_command, deploy=body.deploy
    )
    return AppUpsertResponse(
        site_id=site.id,
        slug=site.slug,
        created=created,
        upload=SourceUploadResponse.model_validate(upload),
        dockerfile_generated=generated,
        pipeline_run_id=run_id,
        hostname=hostname,
        url=hostnames.site_url(site.slug, workspace.slug, tenant_slug),
        host_port=site.host_port,
    )
