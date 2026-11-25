from datetime import date, datetime
from typing import Any, Optional

from sqlalchemy import (JSON, Boolean, Date, DateTime, ForeignKey, Integer, Numeric, String, Text, Time,
                        create_engine, select)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

from . import config

connect_args = {"check_same_thread": False} if config.DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(config.DATABASE_URL, pool_pre_ping=True, connect_args=connect_args)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def utcnow() -> datetime:
    return datetime.utcnow()


class Setting(Base):
    """Tabla compartida con Mi Búsqueda: la clave 'auth' guarda la misma contraseña."""
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON, default=dict)


FAMILY_STATUSES = ["interesada", "evaluacion", "activa", "pausa", "baja"]
FAMILY_LABELS = {"interesada": "Interesada", "evaluacion": "Evaluación", "activa": "Activa",
                 "pausa": "En pausa", "baja": "Ya no viene"}
SOURCES = ["WhatsApp", "Facebook", "Nextdoor", "Volante", "Care.com", "Referido", "Iglesia", "Escuela", "Otro"]


class Family(Base):
    __tablename__ = "tut_families"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    parent_name: Mapped[str] = mapped_column(String(200))
    phone: Mapped[str] = mapped_column(String(60), default="")
    email: Mapped[str] = mapped_column(String(200), default="")
    address: Mapped[str] = mapped_column(String(300), default="")
    language: Mapped[str] = mapped_column(String(40), default="Español")
    source: Mapped[str] = mapped_column(String(40), default="")
    referred_by: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(20), default="interesada")
    rate: Mapped[Optional[float]] = mapped_column(Numeric(8, 2), nullable=True)
    rules_signed: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    portal_token: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    is_new: Mapped[bool] = mapped_column(Boolean, default=False)
    children: Mapped[list["Child"]] = relationship(back_populates="family", cascade="all, delete-orphan",
                                                   order_by="Child.id")
    payments: Mapped[list["Payment"]] = relationship(back_populates="family", cascade="all, delete-orphan",
                                                     order_by="Payment.paid_on.desc()")


class Child(Base):
    __tablename__ = "tut_children"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    family_id: Mapped[int] = mapped_column(ForeignKey("tut_families.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(200))
    birthdate: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    school: Mapped[str] = mapped_column(String(200), default="")
    program: Mapped[str] = mapped_column(String(40), default="")
    allergies: Mapped[str] = mapped_column(String(300), default="")
    emergency: Mapped[str] = mapped_column(String(300), default="")
    pickup: Mapped[str] = mapped_column(String(300), default="")
    photos_ok: Mapped[bool] = mapped_column(Boolean, default=False)
    goals: Mapped[str] = mapped_column(Text, default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    family: Mapped[Family] = relationship(back_populates="children")
    assessments: Mapped[list["Assessment"]] = relationship(back_populates="child", cascade="all, delete-orphan",
                                                           order_by="Assessment.done_on.desc()")

    def age(self, on: Optional[date] = None) -> Optional[int]:
        if not self.birthdate:
            return None
        on = on or date.today()
        b = self.birthdate
        return on.year - b.year - ((on.month, on.day) < (b.month, b.day))


SESSION_STATUSES = ["programada", "dada", "cancelada", "tarde"]
SESSION_LABELS = {"programada": "Programada", "dada": "Dada", "cancelada": "Cancelada a tiempo",
                  "tarde": "Cancelada tarde (se cobra)"}
PLACES = {"familia": "En casa de la familia", "video": "Por video", "mi_casa": "En mi casa", "otro": "Otro lugar"}


class Lesson(Base):
    __tablename__ = "tut_lessons"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    start: Mapped[str] = mapped_column(String(5))  # "16:00"
    minutes: Mapped[int] = mapped_column(Integer, default=60)
    place: Mapped[str] = mapped_column(String(20), default="familia")
    program: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[str] = mapped_column(String(20), default="programada")
    price: Mapped[float] = mapped_column(Numeric(8, 2), default=0)  # total de la sesión
    topic: Mapped[str] = mapped_column(String(300), default="")
    notes: Mapped[str] = mapped_column(Text, default="")  # progreso / nota para los padres
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    attendees: Mapped[list["Attendee"]] = relationship(back_populates="lesson", cascade="all, delete-orphan")


class Attendee(Base):
    __tablename__ = "tut_attendees"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lesson_id: Mapped[int] = mapped_column(ForeignKey("tut_lessons.id", ondelete="CASCADE"), index=True)
    child_id: Mapped[int] = mapped_column(ForeignKey("tut_children.id", ondelete="CASCADE"), index=True)
    charge: Mapped[float] = mapped_column(Numeric(8, 2), default=0)  # lo que paga esta familia por la sesión
    lesson: Mapped[Lesson] = relationship(back_populates="attendees")
    child: Mapped[Child] = relationship()


class Payment(Base):
    __tablename__ = "tut_payments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    family_id: Mapped[int] = mapped_column(ForeignKey("tut_families.id", ondelete="CASCADE"), index=True)
    paid_on: Mapped[date] = mapped_column(Date, index=True)
    amount: Mapped[float] = mapped_column(Numeric(8, 2))
    method: Mapped[str] = mapped_column(String(30), default="Zelle")
    note: Mapped[str] = mapped_column(String(300), default="")
    family: Mapped[Family] = relationship(back_populates="payments")


SKILLS = [
    ("colores", "Nombra los colores básicos"),
    ("formas", "Nombra las formas básicas"),
    ("contar10", "Cuenta hasta 10"),
    ("contar20", "Cuenta hasta 20"),
    ("numeros", "Reconoce los números 1–10"),
    ("letras_may", "Reconoce letras mayúsculas"),
    ("letras_min", "Reconoce letras minúsculas"),
    ("sonidos", "Conoce el sonido de las letras"),
    ("nombre", "Escribe su nombre"),
    ("tijeras", "Usa crayón y tijeras con control"),
    ("instrucciones", "Sigue instrucciones de 2 pasos"),
    ("sight", "Lee palabras frecuentes (sight words)"),
    ("sumas", "Suma y resta hasta 10"),
    ("ingles", "Entiende y responde en inglés"),
    ("espanol", "Entiende y responde en español"),
]


class Assessment(Base):
    __tablename__ = "tut_assessments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    child_id: Mapped[int] = mapped_column(ForeignKey("tut_children.id", ondelete="CASCADE"), index=True)
    done_on: Mapped[date] = mapped_column(Date)
    skills: Mapped[Any] = mapped_column(JSON, default=dict)  # clave -> 0 (aún no), 1 (en proceso), 2 (lo logra)
    notes: Mapped[str] = mapped_column(Text, default="")
    child: Mapped[Child] = relationship(back_populates="assessments")


DEFAULTS: dict[str, Any] = {
    "tut_prefs": {
        "rate_hour": 30, "rate_45": 25, "rate_pair_child": 20, "package_8": 220, "tax_pct": 25,
        "home_license": False, "own_kids_under12": 0, "goal_families": 3, "business_name": "Tutoría Bilingüe Josefina",
        "phone": "", "email": "",
    },
    "tut_checklist": {},
}


def get_setting(db, key: str) -> Any:
    row = db.get(Setting, key)
    base = DEFAULTS.get(key)
    if isinstance(base, dict):
        merged = dict(base)
        if row and isinstance(row.value, dict):
            merged.update(row.value)
        return merged
    return row.value if row else base


def set_setting(db, key: str, value: Any) -> None:
    row = db.get(Setting, key)
    if row:
        row.value = value
    else:
        db.add(Setting(key=key, value=value))
    db.commit()


def init_db() -> None:
    Base.metadata.create_all(engine)
    # Columnas agregadas después de la primera versión (create_all no las agrega a tablas existentes)
    from sqlalchemy import inspect, text
    cols = {c["name"] for c in inspect(engine).get_columns("tut_families")}
    with engine.begin() as conn:
        if "portal_token" not in cols:
            conn.execute(text("ALTER TABLE tut_families ADD COLUMN portal_token VARCHAR(64)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_tut_families_portal_token ON tut_families (portal_token)"))
        if "is_new" not in cols:
            conn.execute(text("ALTER TABLE tut_families ADD COLUMN is_new BOOLEAN DEFAULT FALSE"))
