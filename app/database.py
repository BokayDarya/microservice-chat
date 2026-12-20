import ssl
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import declarative_base, sessionmaker

from app.config import settings


def prepare_async_database_url(raw_url: str) -> tuple[str, dict]:
    """Нормализует строку подключения PostgreSQL (в т.ч. из Neon / Render) для драйвера asyncpg.

    - Очищает случайный префикс `psql ` и кавычки по краям
    - Заменяет любые синхронные схемы (postgres://, postgresql://, postgresql+psycopg2://,
      postgresql+psycopg:// и т.д.) на postgresql+asyncpg://
    - Извлекает параметры sslmode / channel_binding (которые не поддерживаются напрямую в URL asyncpg)
      и при необходимости включает SSL через connect_args.
    """
    url = raw_url.strip()
    if url.lower().startswith("psql "):
        url = url[5:].strip()
    if (url.startswith("'") and url.endswith("'")) or (url.startswith('"') and url.endswith('"')):
        url = url[1:-1].strip()

    parts = urlsplit(url)
    scheme = parts.scheme
    if scheme.lower().startswith("postgres"):
        scheme = "postgresql+asyncpg"

    query_pairs = parse_qsl(parts.query, keep_blank_values=True)
    filtered_pairs = []
    use_ssl = False

    for key, val in query_pairs:
        low_key = key.lower()
        if low_key == "sslmode":
            if val.lower() not in ("disable", "allow", "false", "0"):
                use_ssl = True
            continue
        if low_key in ("channel_binding", "ssl"):
            if low_key == "ssl" and val.lower() not in ("disable", "false", "0"):
                use_ssl = True
            continue
        filtered_pairs.append((key, val))

    # Для облачной БД Neon SSL обязателен даже если sslmode не указан явно
    if parts.hostname and parts.hostname.endswith(".neon.tech"):
        use_ssl = True

    clean_url = urlunsplit(
        (scheme, parts.netloc, parts.path, urlencode(filtered_pairs), parts.fragment)
    )

    connect_args: dict = {}
    if use_ssl:
        ssl_ctx = ssl.create_default_context()
        connect_args["ssl"] = ssl_ctx

    return clean_url, connect_args


DATABASE_URL, CONNECT_ARGS = prepare_async_database_url(settings.DATABASE_URL)

# Асинхронный движок SQLAlchemy с проверкой живости соединений (важно для авто-сна Neon Free Tier)
engine = create_async_engine(
    DATABASE_URL,
    echo=False,
    connect_args=CONNECT_ARGS,
    pool_pre_ping=True,
    pool_recycle=300,
    pool_size=5,
    max_overflow=10,
)

# Фабрика асинхронных сессий БД; expire_on_commit=False позволяет обращаться к полям объектов после commit()
AsyncSessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

# Базовый класс, от которого наследуются все ORM-модели таблиц БД
Base = declarative_base()


async def get_db():
    """Зависимость FastAPI (Dependency), выдающая сессию БД на время обработки одного запроса."""
    async with AsyncSessionLocal() as session:
        yield session
