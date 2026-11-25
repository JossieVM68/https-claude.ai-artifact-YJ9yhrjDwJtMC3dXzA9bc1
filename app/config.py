import os
import secrets

IS_PROD = bool(os.getenv("RENDER"))

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./tutoria.db")
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = "postgresql+psycopg://" + DATABASE_URL[len("postgres://"):]
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = "postgresql+psycopg://" + DATABASE_URL[len("postgresql://"):]

# Clave para firmar la sesión. En producción SIEMPRE viene de la variable de entorno.
SECRET_KEY = os.getenv("SECRET_KEY") or ("" if IS_PROD else "dev-only-" + secrets.token_hex(16))

# Código de un solo uso para crear la contraseña (solo si todavía no existe una).
SETUP_CODE = os.getenv("SETUP_CODE", "")

APP_TZ = os.getenv("APP_TZ", "America/Chicago")

# Dirección pública de la app (Render la pone sola en RENDER_EXTERNAL_URL)
APP_URL = os.getenv("APP_URL", os.getenv("RENDER_EXTERNAL_URL", ""))
