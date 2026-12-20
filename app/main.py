from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Set
import json
import logging

from fastapi import (
    Body,
    Depends,
    FastAPI,
    HTTPException,
    Query,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.responses import FileResponse
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from jose import JWTError, jwt
from passlib.context import CryptContext
from sqlalchemy import func, inspect, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app import models, schemas
from app.config import settings
from app.database import AsyncSessionLocal, engine, get_db

logger = logging.getLogger("chat_app")
INDEX_HTML_PATH = Path(__file__).resolve().parent / "index.html"

# Контекст хэширования паролей с использованием алгоритма bcrypt
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
# Схема OAuth2: указывает FastAPI извлекать Bearer-токен из заголовка Authorization
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="token")


def _run_schema_migrations(sync_conn):
    """Безопасно добавляет новые колонки в существующие таблицы БД (если используется старый volume)."""
    inspector = inspect(sync_conn)
    table_names = set(inspector.get_table_names())

    if "users" in table_names:
        user_cols = {col["name"] for col in inspector.get_columns("users")}
        if "display_name" not in user_cols:
            sync_conn.execute(text("ALTER TABLE users ADD COLUMN display_name VARCHAR(64)"))
            sync_conn.execute(text("UPDATE users SET display_name = username WHERE display_name IS NULL"))
        if "ban_reason" not in user_cols:
            sync_conn.execute(text("ALTER TABLE users ADD COLUMN ban_reason VARCHAR(255)"))
        if "banned_at" not in user_cols:
            sync_conn.execute(text("ALTER TABLE users ADD COLUMN banned_at TIMESTAMP"))
        if "created_at" not in user_cols:
            sync_conn.execute(text("ALTER TABLE users ADD COLUMN created_at TIMESTAMP"))
            sync_conn.execute(text("UPDATE users SET created_at = CURRENT_TIMESTAMP WHERE created_at IS NULL"))

    if "messages" in table_names:
        msg_cols = {col["name"] for col in inspector.get_columns("messages")}
        if "edited_at" not in msg_cols:
            sync_conn.execute(text("ALTER TABLE messages ADD COLUMN edited_at TIMESTAMP"))


async def create_initial_admin():
    """Гарантирует наличие учетной записи главного администратора при запуске приложения."""
    default_login = settings.DEFAULT_ADMIN_USERNAME.strip().lower()
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(models.User).where(func.lower(models.User.username) == default_login)
        )
        existing_admin = result.scalar_one_or_none()

        if existing_admin is None:
            admin_user = models.User(
                username=default_login,
                display_name=settings.DEFAULT_ADMIN_DISPLAY_NAME,
                hashed_password=pwd_context.hash(settings.DEFAULT_ADMIN_PASSWORD),
                is_admin=True,
                is_banned=False,
            )
            db.add(admin_user)
            await db.commit()
        else:
            changed = False
            if not existing_admin.is_admin:
                existing_admin.is_admin = True
                changed = True
            if existing_admin.is_banned:
                existing_admin.is_banned = False
                existing_admin.ban_reason = None
                existing_admin.banned_at = None
                changed = True
            if not existing_admin.display_name or existing_admin.display_name == existing_admin.username:
                existing_admin.display_name = settings.DEFAULT_ADMIN_DISPLAY_NAME
                changed = True
            if changed:
                await db.commit()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Жизненный цикл приложения FastAPI: выполняется при старте и остановке сервера."""
    async with engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)
        await conn.run_sync(_run_schema_migrations)
    await create_initial_admin()
    yield


app = FastAPI(title="Microservice Chat API", lifespan=lifespan)


# --- Вспомогательные функции сериализации ---
def format_dt(dt: Optional[datetime]) -> Optional[str]:
    """Форматирует UTC-время в читаемый вид."""
    if not dt:
        return None
    return dt.strftime("%d.%m.%Y %H:%M")


def serialize_message(
    msg: models.Message,
    owner: Optional[models.User] = None,
    owner_username: Optional[str] = None,
    owner_display_name: Optional[str] = None,
    owner_is_admin: Optional[bool] = None,
) -> dict:
    """Преобразует ORM-модель сообщения в JSON-словарь для WebSocket без риска ленивой загрузки."""
    if owner_username is None:
        author = owner or msg.owner
        owner_username = author.username
        owner_display_name = author.display_name or author.username
        owner_is_admin = author.is_admin

    return {
        "type": "message",
        "id": msg.id,
        "user_id": msg.owner_id,
        "username": owner_username,
        "display_name": owner_display_name or owner_username,
        "is_admin": bool(owner_is_admin),
        "text": msg.content,
        "timestamp": msg.timestamp.strftime("%H:%M") if msg.timestamp else "",
        "full_timestamp": (msg.timestamp.isoformat() + "Z") if msg.timestamp else "",
        "edited": msg.edited_at is not None,
    }


def serialize_notification(notif: models.Notification) -> dict:
    """Преобразует ORM-модель уведомления в JSON-словарь."""
    return {
        "id": notif.id,
        "type": notif.type,
        "title": notif.title,
        "message": notif.message,
        "is_read": notif.is_read,
        "created_at": (notif.created_at.isoformat() + "Z") if notif.created_at else "",
        "time_label": format_dt(notif.created_at) or "",
    }


async def create_notification(
    db: AsyncSession,
    user_id: int,
    notif_type: str,
    title: str,
    message: str,
    is_read: bool = False,
) -> models.Notification:
    """Сохраняет персональное уведомление пользователя в БД."""
    notif = models.Notification(
        user_id=user_id,
        type=notif_type,
        title=title,
        message=message,
        is_read=is_read,
    )
    db.add(notif)
    await db.commit()
    await db.refresh(notif)
    return notif


async def fetch_recent_messages(db: AsyncSession, limit: int = 50) -> List[dict]:
    """Возвращает последние N сообщений чата в хронологическом порядке."""
    result = await db.execute(
        select(models.Message)
        .options(selectinload(models.Message.owner))
        .order_by(models.Message.id.desc())
        .limit(limit)
    )
    history = list(reversed(result.scalars().all()))
    return [serialize_message(m) for m in history]


# --- Управление подключениями WebSocket ---
class ConnectionManager:
    """Менеджер активных WebSocket-подключений, уведомлений и списка пользователей онлайн."""

    def __init__(self):
        # Активные (незабаненные) подключения: {user_id: set[WebSocket]}
        self.active_connections: Dict[int, Set[WebSocket]] = {}
        # Профили пользователей онлайн: {user_id: {"id", "username", "display_name", "is_admin"}}
        self.user_profiles: Dict[int, dict] = {}
        # Ограниченные подключения заблокированных пользователей (только для получения события разбана)
        self.banned_connections: Dict[int, Set[WebSocket]] = {}

    def is_online(self, user_id: int) -> bool:
        return user_id in self.active_connections and len(self.active_connections[user_id]) > 0

    def is_banned_socket_user(self, user_id: int) -> bool:
        return user_id in self.banned_connections and len(self.banned_connections[user_id]) > 0

    async def connect(
        self,
        websocket: WebSocket,
        user_id: int,
        username: str,
        display_name: str,
        is_admin: bool,
    ) -> bool:
        """Принимает WebSocket-соединение и добавляет пользователя в список онлайн.
        Возвращает True, если это первая активная вкладка пользователя."""
        await websocket.accept()
        is_first_tab = not self.is_online(user_id)
        self.active_connections.setdefault(user_id, set()).add(websocket)
        self.user_profiles[user_id] = {
            "id": user_id,
            "username": username,
            "display_name": display_name or username,
            "is_admin": is_admin,
        }
        await self.broadcast_active_users()
        await self.broadcast_to_admins({"type": "users_updated"})
        return is_first_tab

    async def disconnect(self, websocket: WebSocket, user_id: int) -> bool:
        """Удаляет конкретное WebSocket-соединение. Возвращает True, если пользователь полностью ушел в офлайн."""
        was_last_active_tab = False

        if user_id in self.active_connections:
            self.active_connections[user_id].discard(websocket)
            if not self.active_connections[user_id]:
                del self.active_connections[user_id]
                self.user_profiles.pop(user_id, None)
                was_last_active_tab = True

        if user_id in self.banned_connections:
            self.banned_connections[user_id].discard(websocket)
            if not self.banned_connections[user_id]:
                del self.banned_connections[user_id]

        if was_last_active_tab:
            await self.broadcast_active_users()
            await self.broadcast_to_admins({"type": "users_updated"})

        return was_last_active_tab

    async def _send_safe(self, ws: WebSocket, payload_str: str) -> bool:
        try:
            await ws.send_text(payload_str)
            return True
        except Exception:
            return False

    async def broadcast(self, payload: dict, exclude_user_id: Optional[int] = None):
        """Рассылает JSON-сообщение всем активным (незабаненным) участникам чата."""
        payload_str = json.dumps(payload, ensure_ascii=False)
        for uid, sockets in list(self.active_connections.items()):
            if exclude_user_id is not None and uid == exclude_user_id:
                continue
            for ws in list(sockets):
                await self._send_safe(ws, payload_str)

    async def send_to_user(self, user_id: int, payload: dict):
        """Отправляет персональное JSON-событие всем открытым вкладкам пользователя."""
        payload_str = json.dumps(payload, ensure_ascii=False)
        sockets: Set[WebSocket] = set()
        sockets.update(self.active_connections.get(user_id, set()))
        sockets.update(self.banned_connections.get(user_id, set()))
        for ws in list(sockets):
            await self._send_safe(ws, payload_str)

    async def broadcast_to_admins(self, payload: dict):
        """Отправляет системное событие обновления всем онлайн-администраторам."""
        payload_str = json.dumps(payload, ensure_ascii=False)
        for uid, profile in list(self.user_profiles.items()):
            if profile.get("is_admin"):
                for ws in list(self.active_connections.get(uid, set())):
                    await self._send_safe(ws, payload_str)

    async def broadcast_active_users(self):
        """Формирует и рассылает актуальный список пользователей онлайн."""
        users_list = sorted(
            self.user_profiles.values(),
            key=lambda u: (not u["is_admin"], u["display_name"].lower()),
        )
        await self.broadcast({"type": "active_users", "users": users_list})

    async def notify_ban(
        self,
        user_id: int,
        reason: str,
        admin_name: str,
        banned_at_str: str,
        notification_data: dict,
    ):
        """Переводит открытые соединения заблокированного пользователя в ограниченный режим и шлет уведомление."""
        sockets = self.active_connections.pop(user_id, set())
        self.user_profiles.pop(user_id, None)

        if sockets:
            self.banned_connections.setdefault(user_id, set()).update(sockets)
            payload_str = json.dumps(
                {
                    "type": "banned",
                    "banned": True,
                    "reason": reason,
                    "admin_name": admin_name,
                    "banned_at": banned_at_str,
                    "text": f"Вы были заблокированы администратором {admin_name}. Причина: {reason}",
                    "notification": notification_data,
                },
                ensure_ascii=False,
            )
            for ws in list(sockets):
                await self._send_safe(ws, payload_str)

        await self.broadcast_active_users()
        await self.broadcast_to_admins({"type": "users_updated"})

    async def notify_unban(
        self,
        user_id: int,
        username: str,
        display_name: str,
        is_admin: bool,
        admin_name: str,
        comment: Optional[str],
        notification_data: dict,
        history: List[dict],
    ) -> bool:
        """Если разблокированный пользователь еще держит открытую вкладку — мгновенно уведомляет и возвращает в чат."""
        sockets = self.banned_connections.pop(user_id, set())
        if not sockets:
            await self.broadcast_to_admins({"type": "users_updated"})
            return False

        self.active_connections.setdefault(user_id, set()).update(sockets)
        self.user_profiles[user_id] = {
            "id": user_id,
            "username": username,
            "display_name": display_name or username,
            "is_admin": is_admin,
        }

        text_msg = f"Администратор {admin_name} разблокировал ваш аккаунт. Доступ к чату восстановлен!"
        if comment:
            text_msg += f" Комментарий: {comment}"

        payload_str = json.dumps(
            {
                "type": "unbanned",
                "admin_name": admin_name,
                "comment": comment,
                "text": text_msg,
                "notification": notification_data,
                "history": history,
            },
            ensure_ascii=False,
        )
        for ws in list(sockets):
            await self._send_safe(ws, payload_str)

        await self.broadcast_active_users()
        await self.broadcast_to_admins({"type": "users_updated"})
        return True

    async def update_user_role(self, user_id: int, is_admin: bool, notification_data: dict):
        """Обновляет роль онлайн-пользователя в реальном времени и отправляет ему уведомление."""
        if user_id in self.user_profiles:
            self.user_profiles[user_id]["is_admin"] = is_admin
        await self.send_to_user(
            user_id,
            {
                "type": "role_updated",
                "is_admin": is_admin,
                "notification": notification_data,
            },
        )
        await self.broadcast_active_users()
        await self.broadcast_to_admins({"type": "users_updated"})


manager = ConnectionManager()


# --- Вспомогательные функции авторизации ---
def create_access_token(data: dict) -> str:
    """Генерирует подписанный JWT-токен с ограниченным временем жизни."""
    to_encode = data.copy()
    expire = datetime.utcnow() + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def build_ban_detail(user: models.User) -> str:
    """Формирует понятное сообщение о блокировке аккаунта с причиной и датой."""
    reason = user.ban_reason or "Нарушение правил чата"
    when = f" ({format_dt(user.banned_at)})" if user.banned_at else ""
    return f"Ваш аккаунт заблокирован администратором{when}. Причина: {reason}"


async def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db),
) -> models.User:
    """Проверяет JWT-токен для защищенных REST-эндпоинтов и возвращает объект текущего пользователя."""
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        username: Optional[str] = payload.get("sub")
        if username is None:
            raise HTTPException(status_code=401, detail="Неверный токен авторизации")
    except JWTError:
        raise HTTPException(status_code=401, detail="Неверный или истекший токен авторизации")

    result = await db.execute(
        select(models.User).where(func.lower(models.User.username) == username.lower())
    )
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=401, detail="Пользователь не найден")
    return user


async def get_active_user(current_user: models.User = Depends(get_current_user)) -> models.User:
    """Гарантирует, что текущий пользователь не заблокирован."""
    if current_user.is_banned:
        raise HTTPException(status_code=403, detail=build_ban_detail(current_user))
    return current_user


async def get_current_admin(current_user: models.User = Depends(get_active_user)) -> models.User:
    """Гарантирует, что текущий пользователь обладает правами администратора."""
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Требуются права администратора")
    return current_user


async def get_user_ws(token: str, db: AsyncSession) -> Optional[models.User]:
    """Аутентифицирует пользователя по JWT-токену при установке WebSocket-соединения."""
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        username: Optional[str] = payload.get("sub")
        if not username:
            return None
        result = await db.execute(
            select(models.User).where(func.lower(models.User.username) == username.lower())
        )
        return result.scalar_one_or_none()
    except Exception:
        return None


@app.get("/health")
async def health_check():
    """Проверка работоспособности сервиса для облачного хостинга (Render / Docker healthcheck)."""
    return {"status": "ok"}


# --- RESTful Эндпоинты ---
@app.get("/", response_class=FileResponse)
async def get_chat_page():
    """Возвращает главную HTML-страницу веб-интерфейса чата (без кэширования на мобильных браузерах)."""
    return FileResponse(
        INDEX_HTML_PATH,
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


@app.get("/check-username")
async def check_username(
    username: str = Query(..., min_length=1, max_length=64),
    db: AsyncSession = Depends(get_db),
):
    """Проверяет корректность и доступность логина при заполнении формы регистрации."""
    cleaned = username.strip().lower()
    if len(cleaned) < 3 or len(cleaned) > 24:
        return {"available": False, "message": "От 3 до 24 символов"}
    if not schemas.USERNAME_RE.match(cleaned):
        return {"available": False, "message": "Начинается с латинской буквы; только a-z, 0-9, _ . -"}
    if schemas.USERNAME_BAD_SEQ_RE.search(cleaned):
        return {"available": False, "message": "Без двойных символов (.., __, --) и . / - в конце"}
    if cleaned in schemas.RESERVED_USERNAMES:
        return {"available": False, "message": "Логин зарезервирован системой"}

    result = await db.execute(
        select(models.User.id).where(func.lower(models.User.username) == cleaned)
    )
    if result.scalar_one_or_none() is not None:
        return {"available": False, "message": "Этот логин уже занят"}
    return {"available": True, "message": "Логин свободен"}


@app.post("/register", response_model=schemas.UserResponse, status_code=status.HTTP_201_CREATED)
async def register(user: schemas.UserCreate, db: AsyncSession = Depends(get_db)):
    """Регистрирует нового пользователя с валидацией имени, логина и пароля."""
    result = await db.execute(
        select(models.User).where(func.lower(models.User.username) == user.username.lower())
    )
    if result.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Пользователь с таким логином уже существует")

    hashed_pw = pwd_context.hash(user.password)
    db_user = models.User(
        username=user.username,
        display_name=user.display_name,
        hashed_password=hashed_pw,
        is_admin=False,
        is_banned=False,
    )
    db.add(db_user)
    await db.commit()
    await db.refresh(db_user)

    # Создаем приветственное уведомление
    await create_notification(
        db=db,
        user_id=db_user.id,
        notif_type="system",
        title="Добро пожаловать в чат!",
        message=f"Привет, {db_user.display_name}! Вы успешно зарегистрировались под логином @{db_user.username}.",
    )

    # Обновляем список пользователей в открытых админ-панелях
    await manager.broadcast_to_admins({"type": "users_updated"})
    return db_user


@app.post("/token")
async def login(form_data: OAuth2PasswordRequestForm = Depends(), db: AsyncSession = Depends(get_db)):
    """Проверяет логин/пароль, статус блокировки и выдает JWT-токен для входа в чат."""
    normalized_login = form_data.username.strip().lower()
    result = await db.execute(
        select(models.User).where(func.lower(models.User.username) == normalized_login)
    )
    user = result.scalar_one_or_none()

    if not user or not pwd_context.verify(form_data.password, user.hashed_password):
        raise HTTPException(status_code=400, detail="Неверный логин или пароль")

    if user.is_banned:
        raise HTTPException(status_code=403, detail=build_ban_detail(user))

    token = create_access_token(data={"sub": user.username})
    return {
        "access_token": token,
        "token_type": "bearer",
        "user_id": user.id,
        "username": user.username,
        "display_name": user.display_name or user.username,
        "is_admin": user.is_admin,
    }


@app.get("/me", response_model=schemas.UserResponse)
async def get_me(current_user: models.User = Depends(get_active_user)):
    """Возвращает профиль текущего авторизованного пользователя (используется для восстановления сессии)."""
    return current_user


# --- Персональные уведомления ---
@app.get("/notifications")
async def list_notifications(
    current_user: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Возвращает список персональных уведомлений пользователя и количество непрочитанных."""
    result = await db.execute(
        select(models.Notification)
        .where(models.Notification.user_id == current_user.id)
        .order_by(models.Notification.id.desc())
        .limit(50)
    )
    items = result.scalars().all()
    unread_count = sum(1 for n in items if not n.is_read)
    return {
        "notifications": [serialize_notification(n) for n in items],
        "unread_count": unread_count,
    }


@app.post("/notifications/read")
async def mark_all_notifications_read(
    current_user: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Отмечает все уведомления текущего пользователя как прочитанные."""
    await db.execute(
        update(models.Notification)
        .where(
            models.Notification.user_id == current_user.id,
            models.Notification.is_read == False,  # noqa: E712
        )
        .values(is_read=True)
    )
    await db.commit()
    return {"status": "ok"}


@app.post("/notifications/{notif_id}/read")
async def mark_notification_read(
    notif_id: int,
    current_user: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Отмечает конкретное уведомление как прочитанное."""
    result = await db.execute(
        select(models.Notification).where(
            models.Notification.id == notif_id,
            models.Notification.user_id == current_user.id,
        )
    )
    notif = result.scalar_one_or_none()
    if not notif:
        raise HTTPException(status_code=404, detail="Уведомление не найдено")
    notif.is_read = True
    await db.commit()
    return {"status": "ok"}


# --- Операции с сообщениями ---
@app.put("/messages/{message_id}")
async def edit_message(
    message_id: int,
    payload: schemas.MessageUpdate,
    current_user: models.User = Depends(get_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Редактирование собственного сообщения с мгновенным обновлением у всех участников."""
    result = await db.execute(select(models.Message).where(models.Message.id == message_id))
    msg = result.scalar_one_or_none()
    if not msg:
        raise HTTPException(status_code=404, detail="Сообщение не найдено")

    if msg.owner_id != current_user.id:
        raise HTTPException(status_code=403, detail="Можно редактировать только свои сообщения")

    msg.content = payload.content
    msg.edited_at = datetime.utcnow()
    await db.commit()

    await manager.broadcast(
        {
            "type": "message_edited",
            "message_id": msg.id,
            "text": msg.content,
            "edited": True,
        }
    )
    return {"status": "Обновлено", "message_id": msg.id, "content": msg.content}


@app.delete("/messages/{message_id}")
async def delete_message(
    message_id: int,
    current_user: models.User = Depends(get_active_user),
    db: AsyncSession = Depends(get_db),
):
    """Удаляет сообщение (автор может удалить свое, администратор — любое) и уведомляет клиентов."""
    result = await db.execute(select(models.Message).where(models.Message.id == message_id))
    msg = result.scalar_one_or_none()
    if not msg:
        raise HTTPException(status_code=404, detail="Сообщение не найдено")

    if not current_user.is_admin and msg.owner_id != current_user.id:
        raise HTTPException(status_code=403, detail="Вы можете удалять только свои сообщения")

    owner_id = msg.owner_id
    preview = msg.content[:60] + ("..." if len(msg.content) > 60 else "")
    admin_display = current_user.display_name or current_user.username

    await db.delete(msg)
    await db.commit()

    # Если сообщение удалил администратор, отправляем персональное уведомление автору
    if current_user.is_admin and owner_id != current_user.id:
        notif = await create_notification(
            db=db,
            user_id=owner_id,
            notif_type="message_deleted",
            title="Сообщение удалено администратором",
            message=f"Администратор {admin_display} удалил ваше сообщение: «{preview}».",
        )
        await manager.send_to_user(
            owner_id,
            {
                "type": "notification",
                "notification": serialize_notification(notif),
            },
        )

    await manager.broadcast({"type": "message_deleted", "delete": True, "message_id": message_id})
    return {"status": "Успешно удалено"}


# --- Администрирование и модерация ---
@app.get("/admin/users", response_model=List[schemas.AdminUserItem])
async def get_all_users(
    current_admin: models.User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Возвращает полный список зарегистрированных пользователей со статусом онлайн/бан (только для админа)."""
    users_res = await db.execute(select(models.User).order_by(models.User.id.asc()))
    users = users_res.scalars().all()

    counts_res = await db.execute(
        select(models.Message.owner_id, func.count(models.Message.id)).group_by(models.Message.owner_id)
    )
    msg_counts = {uid: cnt for uid, cnt in counts_res.all()}

    items: List[schemas.AdminUserItem] = []
    for u in users:
        items.append(
            schemas.AdminUserItem(
                id=u.id,
                username=u.username,
                display_name=u.display_name or u.username,
                is_admin=u.is_admin,
                is_banned=u.is_banned,
                ban_reason=u.ban_reason,
                banned_at=u.banned_at,
                created_at=u.created_at,
                is_online=manager.is_online(u.id),
                messages_count=msg_counts.get(u.id, 0),
            )
        )

    # Сортировка: сначала админы, затем онлайн, затем офлайн, в конце забаненные
    items.sort(key=lambda x: (x.is_banned, not x.is_admin, not x.is_online, x.display_name.lower()))
    return items


@app.post("/admin/ban/{target_user_id}")
async def ban_user(
    target_user_id: int,
    payload: Optional[schemas.BanRequest] = Body(default=None),
    current_admin: models.User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Блокирует пользователя с указанием причины, сохраняет уведомление и оповещает его в реальном времени."""
    ban_data = payload or schemas.BanRequest()
    reason = ban_data.reason or "Нарушение правил чата"

    result = await db.execute(select(models.User).where(models.User.id == target_user_id))
    target_user = result.scalar_one_or_none()

    if not target_user:
        raise HTTPException(status_code=404, detail="Пользователь не найден")
    if target_user.id == current_admin.id:
        raise HTTPException(status_code=400, detail="Нельзя заблокировать самого себя")
    if target_user.is_admin:
        raise HTTPException(status_code=403, detail="Нельзя заблокировать администратора")
    if target_user.is_banned:
        raise HTTPException(status_code=400, detail="Пользователь уже заблокирован")

    target_user.is_banned = True
    target_user.ban_reason = reason
    target_user.banned_at = datetime.utcnow()
    await db.commit()
    await db.refresh(target_user)

    target_id = target_user.id
    target_username = target_user.username
    target_display = target_user.display_name or target_user.username
    banned_at_str = format_dt(target_user.banned_at) or ""
    admin_name = current_admin.display_name or current_admin.username

    notif = await create_notification(
        db=db,
        user_id=target_id,
        notif_type="ban",
        title="Ваш аккаунт заблокирован",
        message=f"Администратор {admin_name} заблокировал ваш аккаунт. Причина: {reason}",
    )

    await manager.notify_ban(
        user_id=target_id,
        reason=reason,
        admin_name=admin_name,
        banned_at_str=banned_at_str,
        notification_data=serialize_notification(notif),
    )

    await manager.broadcast(
        {
            "type": "system",
            "system": True,
            "text": f"Пользователь {target_display} (@{target_username}) был заблокирован администратором. Причина: {reason}",
        }
    )
    return {
        "status": "Заблокирован",
        "user_id": target_id,
        "reason": reason,
    }


@app.post("/admin/unban/{target_user_id}")
async def unban_user(
    target_user_id: int,
    payload: Optional[schemas.UnbanRequest] = Body(default=None),
    current_admin: models.User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Разблокирует пользователя, создает персональное уведомление и мгновенно восстанавливает доступ."""
    unban_data = payload or schemas.UnbanRequest()
    comment = unban_data.comment

    result = await db.execute(select(models.User).where(models.User.id == target_user_id))
    target_user = result.scalar_one_or_none()

    if not target_user:
        raise HTTPException(status_code=404, detail="Пользователь не найден")
    if not target_user.is_banned:
        raise HTTPException(status_code=400, detail="Пользователь не находится в блокировке")

    target_user.is_banned = False
    target_user.ban_reason = None
    target_user.banned_at = None
    await db.commit()
    await db.refresh(target_user)

    target_id = target_user.id
    target_username = target_user.username
    target_display = target_user.display_name or target_user.username
    target_is_admin = target_user.is_admin
    admin_name = current_admin.display_name or current_admin.username

    notif_text = f"Администратор {admin_name} снял блокировку с вашего аккаунта. Добро пожаловать обратно!"
    if comment:
        notif_text += f" Комментарий: {comment}"

    notif = await create_notification(
        db=db,
        user_id=target_id,
        notif_type="unban",
        title="Ваш аккаунт разблокирован",
        message=notif_text,
    )

    recent_messages = await fetch_recent_messages(db, limit=50)
    reconnected_live = await manager.notify_unban(
        user_id=target_id,
        username=target_username,
        display_name=target_display,
        is_admin=target_is_admin,
        admin_name=admin_name,
        comment=comment,
        notification_data=serialize_notification(notif),
        history=recent_messages,
    )

    await manager.broadcast(
        {
            "type": "system",
            "system": True,
            "text": f"Пользователь {target_display} (@{target_username}) был разблокирован администратором.",
        }
    )
    return {
        "status": "Разблокирован",
        "user_id": target_id,
        "reconnected_live": reconnected_live,
    }


@app.post("/admin/role/{target_user_id}")
async def update_user_role(
    target_user_id: int,
    payload: schemas.RoleUpdateRequest,
    current_admin: models.User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Назначает или снимает права администратора с уведомлением пользователя."""
    result = await db.execute(select(models.User).where(models.User.id == target_user_id))
    target_user = result.scalar_one_or_none()

    if not target_user:
        raise HTTPException(status_code=404, detail="Пользователь не найден")
    if target_user.id == current_admin.id:
        raise HTTPException(status_code=400, detail="Нельзя изменить собственную роль")
    if target_user.username.lower() == settings.DEFAULT_ADMIN_USERNAME.lower():
        raise HTTPException(status_code=403, detail="Нельзя изменить права главного администратора")
    if target_user.is_banned and payload.is_admin:
        raise HTTPException(status_code=400, detail="Нельзя выдать права администратора заблокированному пользователю")
    if target_user.is_admin == payload.is_admin:
        return {"status": "Без изменений", "is_admin": target_user.is_admin}

    target_user.is_admin = payload.is_admin
    await db.commit()
    await db.refresh(target_user)

    target_id = target_user.id
    target_username = target_user.username
    target_display = target_user.display_name or target_user.username
    new_is_admin = target_user.is_admin
    admin_name = current_admin.display_name or current_admin.username

    if payload.is_admin:
        title = "Вы назначены администратором"
        msg = f"Администратор {admin_name} выдал вам права администратора чата."
        sys_text = f"Пользователь {target_display} (@{target_username}) назначен администратором."
    else:
        title = "Права администратора сняты"
        msg = f"Администратор {admin_name} снял с вас права администратора."
        sys_text = f"С пользователя {target_display} (@{target_username}) сняты права администратора."

    notif = await create_notification(
        db=db,
        user_id=target_id,
        notif_type="role",
        title=title,
        message=msg,
    )

    await manager.update_user_role(
        user_id=target_id,
        is_admin=new_is_admin,
        notification_data=serialize_notification(notif),
    )
    await manager.broadcast({"type": "system", "system": True, "text": sys_text})
    return {"status": "Роль обновлена", "user_id": target_id, "is_admin": new_is_admin}


# --- WebSocket Эндпоинт ---
@app.websocket("/ws/chat/")
async def websocket_endpoint(websocket: WebSocket, token: str):
    """Основной WebSocket-канал реального времени: использует короткоживущие сессии БД
    (без удержания соединений пула и без риска MissingGreenlet)."""
    # 1. Аутентификация и первичная загрузка данных в короткоживущей сессии БД
    async with AsyncSessionLocal() as db:
        user = await get_user_ws(token, db)
        if not user or user.is_banned:
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return

        # Сохраняем примитивные значения, чтобы не обращаться к ORM-объекту после закрытия сессии
        user_id = user.id
        username = user.username
        display_name = user.display_name or user.username
        is_admin = user.is_admin

        history = await fetch_recent_messages(db, limit=50)

        notif_res = await db.execute(
            select(models.Notification)
            .where(models.Notification.user_id == user_id)
            .order_by(models.Notification.id.desc())
            .limit(50)
        )
        notifs = notif_res.scalars().all()
        notifs_serialized = [serialize_notification(n) for n in notifs]
        unread_count = sum(1 for n in notifs if not n.is_read)

    # 2. Регистрируем подключение
    is_first_tab = await manager.connect(websocket, user_id, username, display_name, is_admin)
    try:
        # Отправляем историю сообщений и персональные уведомления
        await websocket.send_text(
            json.dumps({"type": "history", "messages": history}, ensure_ascii=False)
        )
        await websocket.send_text(
            json.dumps(
                {
                    "type": "notifications_init",
                    "notifications": notifs_serialized,
                    "unread_count": unread_count,
                },
                ensure_ascii=False,
            )
        )

        if is_first_tab:
            await manager.broadcast(
                {
                    "type": "system",
                    "system": True,
                    "text": f"{display_name} (@{username}) вошел в чат.",
                }
            )

        # 3. Основной цикл обработки событий
        while True:
            raw_data = await websocket.receive_text()

            # Разбираем JSON-пакет или обычный текст
            msg_type = "message"
            text_content = raw_data
            if raw_data.startswith("{"):
                try:
                    parsed = json.loads(raw_data)
                    if isinstance(parsed, dict) and "type" in parsed:
                        msg_type = parsed.get("type", "message")
                        text_content = parsed.get("text", "")
                except json.JSONDecodeError:
                    pass

            # Keepalive ping/pong (не нагружает БД, предотвращает разрывы на мобильных и Nginx)
            if msg_type == "ping":
                await websocket.send_text(json.dumps({"type": "pong"}))
                continue

            # Индикатор набора текста (быстрая проверка в памяти без лишнего запроса к БД)
            if msg_type == "typing":
                if manager.is_banned_socket_user(user_id):
                    continue
                profile = manager.user_profiles.get(user_id)
                cur_display = profile["display_name"] if profile else display_name
                await manager.broadcast(
                    {
                        "type": "typing",
                        "user_id": user_id,
                        "display_name": cur_display,
                    },
                    exclude_user_id=user_id,
                )
                continue

            if msg_type == "message":
                cleaned = str(text_content).strip()
                if not cleaned:
                    continue
                if len(cleaned) > 2000:
                    await websocket.send_text(
                        json.dumps(
                            {
                                "type": "error",
                                "text": "Сообщение слишком длинное (максимум 2000 символов).",
                            },
                            ensure_ascii=False,
                        )
                    )
                    continue

                # Короткоживущая сессия БД: проверяем актуальный статус пользователя и сохраняем сообщение
                async with AsyncSessionLocal() as db:
                    status_res = await db.execute(
                        select(
                            models.User.is_banned,
                            models.User.is_admin,
                            models.User.display_name,
                        ).where(models.User.id == user_id)
                    )
                    row = status_res.first()
                    if not row or row.is_banned or manager.is_banned_socket_user(user_id):
                        await websocket.send_text(
                            json.dumps(
                                {
                                    "type": "error",
                                    "text": "Вы заблокированы и не можете отправлять сообщения.",
                                },
                                ensure_ascii=False,
                            )
                        )
                        continue

                    is_admin = row.is_admin
                    display_name = row.display_name or username

                    new_msg = models.Message(content=cleaned, owner_id=user_id)
                    db.add(new_msg)
                    await db.commit()
                    await db.refresh(new_msg)

                    msg_payload = serialize_message(
                        new_msg,
                        owner_username=username,
                        owner_display_name=display_name,
                        owner_is_admin=is_admin,
                    )

                await manager.broadcast(msg_payload)

    except WebSocketDisconnect:
        was_last = await manager.disconnect(websocket, user_id)
        if was_last:
            await manager.broadcast(
                {
                    "type": "system",
                    "system": True,
                    "text": f"{display_name} (@{username}) покинул чат.",
                }
            )
    except Exception:
        logger.exception("Неожиданная ошибка в WebSocket для user_id=%s", user_id)
        await manager.disconnect(websocket, user_id)
