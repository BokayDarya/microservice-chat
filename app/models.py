from sqlalchemy import Column, Integer, String, Boolean, ForeignKey, DateTime
from sqlalchemy.orm import relationship
from datetime import datetime
from app.database import Base


class User(Base):
    """ORM-модель таблицы пользователей (users)."""

    __tablename__ = "users"

    # Уникальный идентификатор пользователя (первичный ключ)
    id = Column(Integer, primary_key=True, index=True)
    # Уникальный логин пользователя (хранится в нижнем регистре)
    username = Column(String(32), unique=True, index=True, nullable=False)
    # Отображаемое имя пользователя в чате
    display_name = Column(String(64), nullable=False)
    # Хэш пароля (в открытом виде пароли в БД не хранятся)
    hashed_password = Column(String, nullable=False)
    # Флаг прав администратора (по умолчанию обычный пользователь)
    is_admin = Column(Boolean, default=False, nullable=False)
    # Флаг блокировки пользователя администратором
    is_banned = Column(Boolean, default=False, nullable=False)
    # Причина блокировки (если пользователь заблокирован)
    ban_reason = Column(String(255), nullable=True)
    # Дата и время блокировки (по UTC)
    banned_at = Column(DateTime, nullable=True)
    # Дата и время регистрации (по UTC)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    # Связь «один ко многим»: список сообщений пользователя
    messages = relationship("Message", back_populates="owner", cascade="all, delete-orphan")
    # Связь «один ко многим»: персональные уведомления пользователя
    notifications = relationship("Notification", back_populates="user", cascade="all, delete-orphan")


class Message(Base):
    """ORM-модель таблицы сообщений чата (messages)."""

    __tablename__ = "messages"

    # Уникальный идентификатор сообщения (первичный ключ)
    id = Column(Integer, primary_key=True, index=True)
    # Текст сообщения
    content = Column(String(2000), nullable=False)
    # Дата и время отправки сообщения (по UTC)
    timestamp = Column(DateTime, default=datetime.utcnow, nullable=False)
    # Дата и время последнего редактирования (если редактировалось)
    edited_at = Column(DateTime, nullable=True)
    # Внешний ключ, связывающий сообщение с автором из таблицы users
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=False)

    # Обратная связь к объекту пользователя-отправителя
    owner = relationship("User", back_populates="messages")


class Notification(Base):
    """ORM-модель таблицы персональных уведомлений пользователя (notifications)."""

    __tablename__ = "notifications"

    # Уникальный идентификатор уведомления
    id = Column(Integer, primary_key=True, index=True)
    # Пользователь-получатель уведомления
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    # Тип уведомления: ban, unban, role, message_deleted, system
    type = Column(String(32), nullable=False, default="system")
    # Короткий заголовок уведомления
    title = Column(String(120), nullable=False)
    # Подробный текст уведомления
    message = Column(String(500), nullable=False)
    # Отметка о прочтении
    is_read = Column(Boolean, default=False, nullable=False)
    # Дата и время создания уведомления (по UTC)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    # Обратная связь к объекту пользователя
    user = relationship("User", back_populates="notifications")
