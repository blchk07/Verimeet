from fastapi import APIRouter, Depends, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.db.session import get_db
from app.schemas.auth import TokenResponse, UserRegisterRequest, UserResponse
from app.services import auth_service

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Реєстрація нового користувача",
)
def register(
    payload: UserRegisterRequest,
    db: Session = Depends(get_db),
) -> UserResponse:
    """Створює обліковий запис (для прив’язки IoT-пристроїв вкажіть role='organizer')."""
    user = auth_service.register_user(db, payload)
    return UserResponse.model_validate(user)


@router.post("/login", response_model=TokenResponse, summary="Вхід та отримання JWT-токена")
def login(
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
) -> TokenResponse:
    """Автентифікація за формою OAuth2 (у поле username вводьте ваш email). Повертає Bearer JWT."""
    user = auth_service.authenticate_user(db, email=form_data.username, password=form_data.password)
    token = create_access_token(user_id=user.id, role=user.role)
    return TokenResponse(access_token=token)
