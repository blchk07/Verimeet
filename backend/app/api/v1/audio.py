import uuid

from fastapi import APIRouter, Depends, File, Form, Header, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api.deps import get_actor, get_current_user, get_storage
from app.core.storage import LocalFileStorage
from app.db.session import get_db
from app.models.device import IoTDevice
from app.models.user import User
from app.schemas.audio import AudioFileResponse, MeetingAudioAnalysisResponse
from app.services import audio_service, meeting_service

router = APIRouter(prefix="/meetings/{meeting_id}/audio", tags=["audio"])


@router.post("", response_model=AudioFileResponse, status_code=status.HTTP_201_CREATED)
def upload_audio(
    meeting_id: uuid.UUID,
    file: UploadFile = File(...),
    chunk_index: int = Form(default=0, ge=0),
    duration_sec: float | None = Form(default=None, gt=0),
    sample_rate_hz: int | None = Form(default=None, gt=0),
    avg_rms_energy: float | None = Form(default=None, ge=0),
    x_checksum_sha256: str | None = Header(default=None, alias="X-Checksum-SHA256"),
    actor: tuple[User | None, IoTDevice | None] = Depends(get_actor),
    db: Session = Depends(get_db),
    storage: LocalFileStorage = Depends(get_storage),
) -> AudioFileResponse:
    """Upload audio file or chunk from user or Raspberry Pi Zero 2 W with SHA-256 verification."""
    user, device = actor
    meeting = meeting_service.get_meeting_for_actor(
        db, meeting_id, user, device, require_edit=True
    )
    audio = audio_service.upload_audio_file(
        db,
        meeting,
        file,
        storage,
        chunk_index=chunk_index,
        duration_sec=duration_sec,
        sample_rate_hz=sample_rate_hz,
        avg_rms_energy=avg_rms_energy,
        expected_sha256=x_checksum_sha256,
    )
    return AudioFileResponse.model_validate(audio)


@router.get("", response_model=list[AudioFileResponse])
def list_audio(
    meeting_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[AudioFileResponse]:
    """List audio recordings associated with an accessible meeting."""
    meeting_service.get_meeting_checked(db, meeting_id, current_user)
    items = audio_service.list_audio_files(db, meeting_id)
    return [AudioFileResponse.model_validate(item) for item in items]


@router.get("/{audio_id}/stream")
def stream_audio(
    meeting_id: uuid.UUID,
    audio_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: LocalFileStorage = Depends(get_storage),
) -> FileResponse:
    """Stream meeting audio with native HTTP Range (206 Partial Content) support."""
    meeting_service.get_meeting_checked(db, meeting_id, current_user)
    audio = audio_service.get_audio_file(db, meeting_id, audio_id)
    path = storage.resolve_path(audio.storage_key)
    return FileResponse(
        path=path,
        media_type=audio.mime_type,
        filename=audio.original_filename,
    )


@router.post("/analyze", response_model=MeetingAudioAnalysisResponse)
def analyze_audio(
    meeting_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: LocalFileStorage = Depends(get_storage),
) -> MeetingAudioAnalysisResponse:
    """Analyze uploaded WAV audio chunks using RMS Energy and adaptive VAD (MF-2)."""
    meeting_service.get_meeting_checked(db, meeting_id, current_user, require_edit=True)
    return audio_service.analyze_meeting_audio(db, meeting_id, storage)
