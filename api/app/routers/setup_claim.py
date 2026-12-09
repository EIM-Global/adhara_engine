"""First sign-in on a fresh marketplace instance.

    GET  /api/v1/setup/claim   public — is a setup code waiting to be used, and a hint
    POST /api/v1/setup/claim   {"code": "...", "email": "..."} → the first admin token (once)
"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.services import bootstrap

router = APIRouter(tags=["setup"])


class ClaimBody(BaseModel):
    code: str = Field(..., min_length=1, max_length=256)
    email: str | None = Field(None, max_length=255, description="Shown as the owner of the admin token")


@router.get("/api/v1/setup/claim")
def claim_status(db: Session = Depends(get_db)):
    return bootstrap.claim_status(db)


@router.post("/api/v1/setup/claim")
def claim(body: ClaimBody, db: Session = Depends(get_db)):
    try:
        token = bootstrap.claim(db, body.code, email=(body.email or "").strip() or None)
    except bootstrap.ClaimError as e:
        raise HTTPException(status_code=e.status, detail=e.message)
    return {
        "token": token,
        "message": "Save this token now: it is shown only once. It has full admin access.",
    }
