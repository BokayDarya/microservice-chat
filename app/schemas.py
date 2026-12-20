import re
from datetime import datetime
from typing import Optional
from pydantic import BaseModel, field_validator, model_validator


# Логин: начинается с латинской буквы, 3–24 символа, допускаются латиница, цифры, _ . -
USERNAME_RE = re.compile(r"^[a-z][a-z0-9_.-]{2,23}$")
# Запрещаем подряд идущие спецсимволы (.., __, --) и завершение точкой/дефисом
USERNAME_BAD_SEQ_RE = re.compile(r"(\.\.|__|--) | [.-]$", re.VERBOSE)

# Отображаемое имя: буквы (кириллица/латиница), цифры, пробелы, дефис, точка
DISPLAY_NAME_RE = re.compile(r"^[a-zA-Zа-яА-ЯёЁ0-9 .\-]+$")
HAS_LETTER_RE = re.compile(r"[a-zA-Zа-яА-ЯёЁ]")
HAS_DIGIT_RE = re.compile(r"\d")

RESERVED_USERNAMES = {
    "admin",
    "administrator",
    "root",
    "system",
    "moderator",
    "support",
    "bot",
    "server",
    "null",
    "undefined",
}

RESERVED_DISPLAY_NAMES = {
    "администратор",
    "админ",
    "admin",
    "administrator",
    "система",
    "system",
    "модератор",
    "moderator",
    "поддержка",
    "support",
}


class UserCreate(BaseModel):
    """Схема входящих данных при регистрации нового пользователя с полной валидацией."""

    username: str                        # Уникальный логин пользователя
    display_name: str                    # Отображаемое имя пользователя в чате
    password: str                        # Пароль (хэшируется на сервере)
    password_confirm: Optional[str] = None  # Подтверждение пароля (опционально для API, обязательно в форме)

    @field_validator("username")
    @classmethod
    def validate_username(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if len(cleaned) < 3 or len(cleaned) > 24:
            raise ValueError("Логин должен содержать от 3 до 24 символов")
        if not USERNAME_RE.match(cleaned):
            raise ValueError(
                "Логин должен начинаться с латинской буквы и содержать только латиницу, цифры и символы _ . -"
            )
        if USERNAME_BAD_SEQ_RE.search(cleaned):
            raise ValueError("Логин не должен заканчиваться на . или - и содержать подряд .., __ или --")
        if cleaned in RESERVED_USERNAMES:
            raise ValueError("Этот логин зарезервирован системой")
        return cleaned

    @field_validator("display_name")
    @classmethod
    def validate_display_name(cls, v: str) -> str:
        cleaned = " ".join(v.strip().split())
        if len(cleaned) < 2 or len(cleaned) > 40:
            raise ValueError("Имя пользователя должно содержать от 2 до 40 символов")
        if not DISPLAY_NAME_RE.match(cleaned):
            raise ValueError("Имя может содержать только буквы (русские/латинские), цифры, пробел, точку и дефис")
        if not HAS_LETTER_RE.search(cleaned):
            raise ValueError("Имя пользователя должно содержать хотя бы одну букву")
        if cleaned.lower() in RESERVED_DISPLAY_NAMES:
            raise ValueError("Это имя зарезервировано системой")
        return cleaned

    @field_validator("password")
    @classmethod
    def validate_password(cls, v: str) -> str:
        if len(v) < 6 or len(v) > 100:
            raise ValueError("Пароль должен содержать от 6 до 100 символов")
        if v != v.strip() or not v.strip():
            raise ValueError("Пароль не должен начинаться или заканчиваться пробелом")
        if not HAS_LETTER_RE.search(v) or not HAS_DIGIT_RE.search(v):
            raise ValueError("Пароль должен содержать минимум одну букву и одну цифру")
        return v

    @model_validator(mode="after")
    def validate_cross_fields(self) -> "UserCreate":
        if self.password.lower() == self.username.lower():
            raise ValueError("Пароль не должен совпадать с логином")
        if self.password_confirm is not None and self.password != self.password_confirm:
            raise ValueError("Пароли не совпадают")
        return self


class UserResponse(BaseModel):
    """Схема публичных данных о пользователе, возвращаемых API (без пароля)."""

    id: int
    username: str
    display_name: str
    is_admin: bool
    is_banned: bool = False
    ban_reason: Optional[str] = None
    banned_at: Optional[datetime] = None
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class AdminUserItem(UserResponse):
    """Расширенная схема пользователя для панели администратора."""

    is_online: bool = False
    messages_count: int = 0


class BanRequest(BaseModel):
    """Схема тела запроса при блокировке пользователя."""

    reason: Optional[str] = "Нарушение правил чата"

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, v: Optional[str]) -> str:
        if not v or not v.strip():
            return "Нарушение правил чата"
        return v.strip()[:255]


class UnbanRequest(BaseModel):
    """Схема тела запроса при разблокировке пользователя."""

    comment: Optional[str] = None

    @field_validator("comment")
    @classmethod
    def validate_comment(cls, v: Optional[str]) -> Optional[str]:
        if not v or not v.strip():
            return None
        return v.strip()[:255]


class RoleUpdateRequest(BaseModel):
    """Схема изменения роли пользователя (администратор / пользователь)."""

    is_admin: bool


class MessageUpdate(BaseModel):
    """Схема редактирования собственного сообщения."""

    content: str

    @field_validator("content")
    @classmethod
    def validate_content(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Текст сообщения не может быть пустым")
        if len(cleaned) > 2000:
            raise ValueError("Сообщение слишком длинное (максимум 2000 символов)")
        return cleaned


class NotificationResponse(BaseModel):
    """Схема персонального уведомления пользователя."""

    id: int
    type: str
    title: str
    message: str
    is_read: bool
    created_at: datetime

    class Config:
        from_attributes = True


class MessageResponse(BaseModel):
    """Схема сообщения чата для сериализации в JSON."""

    id: int
    content: str
    timestamp: datetime
    edited_at: Optional[datetime] = None
    owner: UserResponse

    class Config:
        from_attributes = True
