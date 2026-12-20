from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Класс конфигурации приложения. Значения могут переопределяться переменными окружения."""

    # Строка подключения к базе данных PostgreSQL через асинхронный драйвер asyncpg
    DATABASE_URL: str = "postgresql+asyncpg://postgres:postgres@db/chatdb"
    # Секретный ключ для подписи и проверки JWT-токенов авторизации
    SECRET_KEY: str = "supersecret_key_for_jwt_tokens"
    # Алгоритм шифрования/подписи JWT-токенов
    ALGORITHM: str = "HS256"
    # Время жизни токена доступа в минутах
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 120
    # Учетные данные администратора по умолчанию, создаваемого при первом запуске
    DEFAULT_ADMIN_USERNAME: str = "admin"
    DEFAULT_ADMIN_PASSWORD: str = "1111"
    DEFAULT_ADMIN_DISPLAY_NAME: str = "Администратор"


# Единый экземпляр настроек, используемый во всех модулях приложения
settings = Settings()
