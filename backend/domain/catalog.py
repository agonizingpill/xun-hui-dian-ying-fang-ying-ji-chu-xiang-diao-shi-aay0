from fastapi import HTTPException
from sqlalchemy import select
from core.db import transaction
from domain.booth_tables import booths, measurements, receipts
from domain.lens_tables import lenses, loans
from domain.trial_tables import trial_attempts, trial_sheets


def lookup(conn, table, code, lock=False):
    statement = select(table).where(table.c.code == code)
    if lock:
        statement = statement.with_for_update()
    row = conn.execute(statement).mappings().first()
    if row is None:
        raise HTTPException(404, f'编号 {code} 不存在')
    return dict(row)


def records(conn, table, filters=(), limit=150):
    statement = select(table).where(*filters).order_by(table.c.code.desc()).limit(limit)
    return [dict(row) for row in conn.execute(statement).mappings()]


def power_board():
    with transaction() as conn:
        return {'booths': records(conn, booths), 'receipts': records(conn, receipts)}


def report_board(booth_code):
    with transaction() as conn:
        booth = lookup(conn, booths, booth_code)
        reports = records(conn, measurements, (measurements.c.booth_code == booth_code,))
        loan = active_loan(conn, booth_code)
        sheets = records(conn, trial_sheets, (trial_sheets.c.booth_code == booth_code,))
        return {'booth': booth, 'reports': reports, 'active_loan': loan,
                'trials': [trial_view(conn, sheet) for sheet in sheets]}


def cabinet():
    with transaction() as conn:
        return {'lenses': records(conn, lenses), 'loans': records(conn, loans)}


def active_loan(conn, booth_code):
    rows = records(conn, loans, (loans.c.booth_code == booth_code, loans.c.state == 'active'), 1)
    return rows[0] if rows else None


def trial_view(conn, sheet):
    """把试调单连同现场复测记录一起序列化，供校准页查询试调值与结单状态。"""
    row = dict(sheet)
    row.pop('open_slot', None)
    row['attempts'] = [dict(item) for item in conn.execute(
        select(trial_attempts).where(trial_attempts.c.sheet_code == row['code'])
        .order_by(trial_attempts.c.id)).mappings()]
    if row['status'] == 'closed':
        row['closed'] = dict(conn.execute(select(measurements).where(
            measurements.c.code == row['closed_measurement'])).mappings().first())
    else:
        row['closed'] = None
    base = conn.execute(select(measurements).where(
        measurements.c.code == row['base_measurement'])).mappings().first()
    row['base'] = dict(base) if base is not None else None
    return row
