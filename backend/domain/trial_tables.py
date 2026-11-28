from sqlalchemy import (CheckConstraint, Column, DateTime, Float, ForeignKey, Integer, JSON, String, Table)
from core.db import metadata

trial_sheets = Table(
    'trial_sheets', metadata,
    Column('code', String(24), primary_key=True),
    Column('booth_code', String(24), ForeignKey('projection_booths.code'), nullable=False),
    Column('base_measurement', String(24), ForeignKey('card_measurements.code'), nullable=False),
    Column('receipt_revision', Integer, nullable=False),
    Column('optical_epoch', Integer, nullable=False),
    Column('changed_fields', JSON, nullable=False),
    Column('proposed', JSON, nullable=False),
    Column('probability', Float, nullable=False),
    Column('status', String(12), nullable=False, default='open'),
    Column('open_slot', String(24), unique=True),
    Column('closed_measurement', String(24), ForeignKey('card_measurements.code'), unique=True),
    Column('opened_by', String(100), nullable=False),
    Column('closed_by', String(100)),
    Column('opened_at', DateTime, nullable=False),
    Column('closed_at', DateTime),
    CheckConstraint("status IN ('open','closed','stale')"),
    CheckConstraint('probability BETWEEN 0 AND 1'),
)

trial_attempts = Table(
    'trial_attempts', metadata,
    Column('id', Integer, primary_key=True, autoincrement=True),
    Column('sheet_code', String(24), ForeignKey('trial_sheets.code'), nullable=False),
    Column('measurement_code', String(24), ForeignKey('card_measurements.code'), nullable=False, unique=True),
    Column('artifact', String(24), nullable=False),
    Column('probability', Float, nullable=False),
    Column('clean', Integer, nullable=False),
    Column('recorded_by', String(100), nullable=False),
    Column('recorded_at', DateTime, nullable=False),
    CheckConstraint("artifact IN ('clean','soft_focus','color_shift','flicker')"),
    CheckConstraint('probability BETWEEN 0 AND 1'),
)
