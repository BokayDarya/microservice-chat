from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import declarative_base, sessionmaker
from app.config import settings

# Асинхронный движок SQLAlchemy с проверкой живости соединений (pool_pre_ping) и ротацией пула
engine = create_async_engine(
    settings.DATABASE_URL,
    echo=False,
    pool_pre_ping=True,
    pool_recycle=1800,
    pool_size=10,
    max_overflow=20,
)

# Фабрика асинхронных сессий БД; expire_on_commit=False позволяет обращаться к полям объектов после commit()
AsyncSessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

# Базовый класс, от которого наследуются все ORM-модели таблиц БД
Base = declarative_base()


async def get_db():
    """Зависимость FastAPI (Dependency), выдающая сессию БД на время обработки одного запроса."""
    async with AsyncSessionLocal() as session:
        yield session
