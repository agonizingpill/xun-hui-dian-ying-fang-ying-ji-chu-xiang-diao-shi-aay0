"""试调单：从现场可调刻度里找改动项最少的干净读数组合，并跟踪复测与结单。

可调刻度是现场可填的档位（默认取校准卡录入页 0~1、步进 0.01 的档位，可由开单方按现场给出）。
搜索把四个字段分成「保留原值」和「改动」两组：改动字段遍历各自档位，其余保留原检测读数。
改动项数从 0 到 4 逐级增加；首个存在可行组合的项数就是最少项数。
同项数内优先概率更高、其次总偏离更小、再按读数序列取较小者。
读数与原值相差不超过容差的档位按未改动处理，不会虚增改动项。
任何项数都没有组合能让模型判 clean 并达到放映门槛时，判定为无解。
"""
from datetime import datetime, timezone
from itertools import combinations
from uuid import uuid4

import numpy as np
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from core.audit import record
from core.db import transaction
from core.queueing import submit
from domain.booth_tables import booths, measurements
from domain.call_sheet import MIN_CLEAN_PROBABILITY, current
from domain.catalog import active_loan, lookup, trial_view
from domain.learning import FEATURES, fitted
from domain.outlet import powered
from domain.states import Artifact
from domain.trial_tables import trial_attempts, trial_sheets

THRESHOLD = MIN_CLEAN_PROBABILITY
DIAL = tuple(round(index / 100, 2) for index in range(101))
ANCHOR = (0.10, 0.11, 0.10, 0.09)
TOLERANCE = .005
BLOCK = 250_000
HEAD = 24
CAP = 400_000


def _clean_chances(rows):
    model, report = fitted()
    clean = [str(label) for label in report['labels']].index(Artifact.CLEAN)
    rows = np.asarray(rows, dtype=float).reshape(-1, 4)
    chances = np.empty(len(rows))
    for start in range(0, len(rows), BLOCK):
        chances[start:start + BLOCK] = model.predict_proba(rows[start:start + BLOCK])[:, clean]
    return chances


def _ticks(dials):
    """现场给出的可调刻度；未给出的字段沿用校准卡录入页的整段 0.01 档位。"""
    source = dials.model_dump() if hasattr(dials, 'model_dump') else (dials or {})
    return {field: tuple(sorted({round(float(value), 2) for value in source[field]}))
            if source.get(field) else DIAL for field in FEATURES}


def _levels(base, ticks, field):
    """该字段可用的档位；与原值相差在容差内的档位保留原值、不算改动。"""
    axis = FEATURES.index(field)
    keep = float(base[axis])
    return (keep,) + tuple(level for level in ticks[field] if abs(level - keep) > TOLERANCE)


def _grid(base, axes):
    """axes 为若干 (字段下标, 档位元组)；其余字段保持原值。"""
    if not axes:
        return np.asarray(base, dtype=float).reshape(1, 4)
    rows = np.tile(np.asarray(base, dtype=float), (int(np.prod([len(levels) for _, levels in axes])), 1))
    meshes = np.meshgrid(*[levels for _, levels in axes], indexing='ij')
    for mesh, (field, _) in zip(meshes, axes):
        rows[:, field] = mesh.ravel()
    return rows


def _candidate(base, row, probability):
    proposed = {field: float(base[axis]) for axis, field in enumerate(FEATURES)}
    for axis, field in enumerate(FEATURES):
        if abs(row[axis] - base[axis]) > TOLERANCE:
            proposed[field] = round(float(row[axis]), 2)
    changed = [field for field in FEATURES
               if abs(proposed[field] - base[FEATURES.index(field)]) > TOLERANCE]
    spread = sum(abs(proposed[field] - base[FEATURES.index(field)]) for field in FEATURES)
    return {'changed_fields': changed, 'probability': float(probability), 'proposed': proposed,
            'deviation': round(spread, 6)}


def _rank(point):
    return (-point['probability'], point['deviation'],
            tuple(point['proposed'][field] for field in FEATURES))


def _best_in(rows, base):
    """在候选读数里择优；落成试调值会取整到 0.01，按落位后的读数复核一次概率。"""
    chances = _clean_chances(rows)
    passing = np.flatnonzero(chances >= THRESHOLD)
    if not passing.size:
        return None
    chosen = passing[np.argsort(-chances[passing])][:HEAD]
    best = None
    remain = HEAD
    for index in chosen:
        point = _candidate(base, rows[index], chances[index])
        if point['probability'] < THRESHOLD:
            continue
        if best is None or _rank(point) < _rank(best):
            best = point
        remain -= 1
        if remain <= 0:
            break
    return best


def _pick(rows, base):
    return _best_in(rows, base)


def _changed_ticks(base, ticks, field):
    axis = FEATURES.index(field)
    keep = float(base[axis])
    return tuple(level for level in ticks[field] if abs(level - keep) > TOLERANCE)


def _hillclimb(base, ticks, fields, seed=None):
    """组合空间较大时退化：从接近干净基准的档位起步，逐字段局部下降。"""
    if seed is not None:
        best = _pick(np.asarray([[seed[field] for field in FEATURES]]), base)
    else:
        vector = [float(value) for value in base]
        for field in fields:
            options = _changed_ticks(base, ticks, field)
            if not options:
                return None
            target = (0.10, 0.11, 0.10, 0.09)[FEATURES.index(field)]
            vector[FEATURES.index(field)] = min(options, key=lambda level: (abs(level - target), -level))
        best = _pick(np.asarray([vector]), base)
    if best is None:
        return None
    for _ in range(8):
        moved = False
        for field in fields:
            options = _changed_ticks(base, ticks, field)
            if not options:
                continue
            probe = np.tile(np.asarray([best['proposed'][name] for name in FEATURES]), (len(options), 1))
            probe[:, FEATURES.index(field)] = options
            point = _pick(probe, base)
            if point is not None and _rank(point) < _rank(best):
                best, moved = point, True
        if not moved:
            break
    return best


def search(base, dials=None):
    """返回改动项最少、模型判 clean 且达到放映门槛的组合；刻度内无解时返回 None。"""
    readings = [float(value) for value in base]
    ticks = _ticks(dials)
    for count in range(4):
        best = None
        for fields in combinations(FEATURES, count):
            axes = [(FEATURES.index(field), _levels(readings, ticks, field)) for field in fields]
            point = _pick(_grid(readings, axes), readings)
            if point is not None and (best is None or _rank(point) < _rank(best)):
                best = point
        if best is not None:
            return best
    return _four(readings, ticks)


COARSE = tuple(round(index / 20, 2) for index in range(21))


def _four(readings, ticks):
    """四项都要改：先试接近干净基准的档位和粗网格，再做 0.01 档位局部下降。"""
    axes = [(axis, _changed_ticks(readings, ticks, field)) for axis, field in enumerate(FEATURES)]
    if any(not levels for _, levels in axes):
        return None
    seed = [min(levels, key=lambda level: abs(level - ANCHOR[axis])) for axis, levels in axes]
    best = _pick(np.asarray([seed], dtype=float), readings)
    for step in (COARSE, tuple(round(index / 10, 1) for index in range(11))):
        coarse = [(axis, tuple(level for level in levels if level in step)) for axis, levels in axes]
        if any(not levels for _, levels in coarse):
            continue
        if int(np.prod([len(levels) for _, levels in coarse])) > CAP:
            continue
        point = _pick(_grid(readings, coarse), readings)
        if point is not None and (best is None or _rank(point) < _rank(best)):
            best = point
    if best is not None:
        return _hillclimb(readings, ticks, FEATURES, seed=best['proposed'])
    return None


def _retire(conn, sheet, user):
    """在办单的电气或光学版本已过期：移出占位，不能再用它复测或结单。"""
    conn.execute(trial_sheets.update().where(trial_sheets.c.code == sheet['code'])
                 .values(status='stale', open_slot=None))
    record(conn, user, f'trial-stale:{sheet["code"]}')


def _open_sheet(conn, booth_code, lock=False):
    statement = select(trial_sheets).where(
        trial_sheets.c.booth_code == booth_code, trial_sheets.c.status == 'open') \
        .order_by(trial_sheets.c.opened_at.desc())
    if lock:
        statement = statement.with_for_update()
    return conn.execute(statement).mappings().first()


def _join(conn, user, sheet):
    record(conn, user, f'trial-join:{sheet["code"]}')
    return {'reused': True, 'sheet': trial_view(conn, dict(sheet))}


def open_sheet(booth_code, form, user):
    """拿已签入的检测开试调单；同工位已有在办单据时，后到者直接接着办。"""
    with transaction() as conn:
        booth = lookup(conn, booths, booth_code)
        powered(booth)
        base = lookup(conn, measurements, form.measurement_code)
        current(booth, base)
        existing = _open_sheet(conn, booth_code)
        if existing is not None:
            if (existing['receipt_revision'], existing['optical_epoch']) == \
                    (booth['receipt_revision'], booth['optical_epoch']):
                return _join(conn, user, existing)
            _retire(conn, existing, user)
    solution = search([base[field] for field in FEATURES], form.dials)
    if solution is None:
        raise HTTPException(409, '在可调刻度内无解：没有任何改动组合能让模型判干净并达到放映门槛')
    with transaction() as conn:
        booth = lookup(conn, booths, booth_code, lock=True)
        powered(booth)
        base = lookup(conn, measurements, form.measurement_code)
        current(booth, base)
        existing = _open_sheet(conn, booth_code, lock=True)
        if existing is not None:
            if (existing['receipt_revision'], existing['optical_epoch']) == \
                    (booth['receipt_revision'], booth['optical_epoch']):
                return _join(conn, user, existing)
            _retire(conn, existing, user)
        code = 'TS-' + uuid4().hex[:8].upper()
        try:
            with conn.begin_nested():
                conn.execute(trial_sheets.insert().values(
                    code=code, booth_code=booth_code, base_measurement=form.measurement_code,
                    receipt_revision=booth['receipt_revision'], optical_epoch=booth['optical_epoch'],
                    changed_fields=solution['changed_fields'], proposed=solution['proposed'],
                    probability=solution['probability'], status='open', open_slot=booth_code,
                    opened_by=user['sub'], opened_at=datetime.now(timezone.utc)))
        except IntegrityError:
            existing = _open_sheet(conn, booth_code)
            if existing is None:
                raise
            return _join(conn, user, existing)
        record(conn, user, f'trial-open:{code}:{form.measurement_code}')
        return {'reused': False, 'sheet': trial_view(conn, lookup(conn, trial_sheets, code))}


def _sheet(conn, booth_code, sheet_code, lock=False):
    sheet = lookup(conn, trial_sheets, sheet_code, lock=lock)
    if sheet['booth_code'] != booth_code:
        raise HTTPException(409, '该试调单不属于此放映位')
    return sheet


def _same_epoch(booth, sheet):
    if (booth['receipt_revision'], booth['optical_epoch']) != \
            (sheet['receipt_revision'], sheet['optical_epoch']):
        raise HTTPException(409, '工位电气或光学版本已改变，请重新开试调单')


def retest(booth_code, sheet_code, form, user):
    """按现场实测值提交复测计算；没过的复测同样签入并留在原单。"""
    with transaction() as conn:
        booth = lookup(conn, booths, booth_code)
        powered(booth)
        sheet = _sheet(conn, booth_code, sheet_code)
        if sheet['status'] != 'open':
            raise HTTPException(409, '该试调单已结单，可另开新单')
        _same_epoch(booth, sheet)
        if form.card != booth['title_card']:
            raise HTTPException(409, f"此放映位应使用校准卡 {booth['title_card']}")
        if form.source_measurement and form.source_measurement != sheet['base_measurement']:
            raise HTTPException(409, f"复测须引用本试调单的原检测 {sheet['base_measurement']}")
        reading = form.model_dump()
        payload = {'booth_code': booth_code, 'receipt_revision': booth['receipt_revision'],
                   'optical_epoch': booth['optical_epoch'], 'card': reading['card'],
                   'source_measurement': sheet['base_measurement'], 'sheet_code': sheet_code,
                   'sensors': {field: reading[field] for field in FEATURES}}
    return submit(user, payload)


def validate_saved(conn, booth, prompt):
    """签入复测前核对：试调单仍在办、工位版本、校准卡与引用原检测都吻合。"""
    sheet = _sheet(conn, booth['code'], prompt['sheet_code'], lock=True)
    if sheet['status'] != 'open':
        raise HTTPException(409, '该试调单已结单，不能再次签入复测')
    _same_epoch(booth, sheet)
    if prompt['card'] != booth['title_card']:
        raise HTTPException(409, f"此放映位应使用校准卡 {booth['title_card']}")
    if prompt['source_measurement'] != sheet['base_measurement']:
        raise HTTPException(409, f"复测须引用本试调单的原检测 {sheet['base_measurement']}")
    loan = active_loan(conn, booth['code'])
    if loan and sheet['base_measurement'] != loan['original_measurement']:
        raise HTTPException(409, '替用镜头在位，复测要引用换镜前的原异常检测')
    return sheet


def eligible(report):
    return report['artifact'] == Artifact.CLEAN and report['probability'] >= THRESHOLD


def record_attempt(conn, sheet, report, user):
    """把复测挂到试调单；同一检测只登记一次。"""
    present = conn.execute(select(trial_attempts.c.id).where(
        trial_attempts.c.measurement_code == report['code']).where(
        trial_attempts.c.sheet_code == sheet['code'])).first()
    if present is not None:
        return
    conn.execute(trial_attempts.insert().values(
        sheet_code=sheet['code'], measurement_code=report['code'],
        artifact=report['artifact'], probability=report['probability'], clean=int(eligible(report)),
        recorded_by=user['sub'], recorded_at=datetime.now(timezone.utc)))


def _settle(conn, sheet, measurement_code, user):
    """结单：清空工位占位，同一工位之后可以再开新单。"""
    conn.execute(trial_sheets.update().where(trial_sheets.c.code == sheet['code'])
                 .values(status='closed', closed_measurement=measurement_code,
                         closed_by=user['sub'], closed_at=datetime.now(timezone.utc), open_slot=None))
    record(conn, user, f'trial-close:{sheet["code"]}:{measurement_code}')


def _latest(conn, sheet_code):
    row = conn.execute(select(trial_attempts.c.measurement_code).where(
        trial_attempts.c.sheet_code == sheet_code)
        .order_by(trial_attempts.c.id.desc())).first()
    return row[0] if row else None


def _attempt(conn, sheet_code, measurement_code):
    return conn.execute(select(trial_attempts).where(
        trial_attempts.c.sheet_code == sheet_code,
        trial_attempts.c.measurement_code == measurement_code)).mappings().first()


def close(booth_code, sheet_code, form, user):
    """用已签入的实测结单；恢复后重试只读已存结果，不重复签入。"""
    with transaction() as conn:
        sheet = _sheet(conn, booth_code, sheet_code, lock=True)
        if sheet['status'] == 'closed':
            if form.measurement_code and form.measurement_code != sheet['closed_measurement']:
                raise HTTPException(409, '该试调单已用另一次实测结单')
            return trial_view(conn, sheet)
        booth = lookup(conn, booths, booth_code)
        _same_epoch(booth, sheet)
        measurement_code = form.measurement_code or _latest(conn, sheet_code)
        if measurement_code is None:
            raise HTTPException(409, '该试调单还没有现场复测，不能结单')
        if _attempt(conn, sheet_code, measurement_code) is None:
            raise HTTPException(409, '该检测不是本试调单的复测，不能结单')
        latest = _latest(conn, sheet_code)
        if latest is not None and measurement_code != latest:
            raise HTTPException(409, f'该复测之后还有实测 {latest}，请在最新一次上结单')
        report = lookup(conn, measurements, measurement_code)
        if not eligible(report):
            raise HTTPException(409, '复测未判干净或未达到放映门槛，留在原单继续调试')
        _settle(conn, sheet, report['code'], user)
        return trial_view(conn, lookup(conn, trial_sheets, sheet_code))
