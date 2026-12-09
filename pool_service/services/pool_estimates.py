"""Deterministic v1 worksheet. Unknown prices and engineering data stay unknown."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, ROUND_UP
from datetime import datetime
import re

from . import estimate_designer as designer
from . import estimate_embedded as embedded
from . import estimate_works as works
from . import estimate_primary as primary
from . import estimate_technology as technology
from . import estimate_level_control as level_control
from . import estimate_construction as construction
from . import estimate_plaster_systems as plaster_systems
from . import estimate_pvc as pvc
from . import estimate_lighting as lighting
from . import estimate_embedded_installation as installation
from . import estimate_layout as layout
from . import estimate_liner, estimate_liner_corner as corner
from . import estimate_finishing_work as finishing_work
from . import estimate_consumables as consumables
from . import estimate_temperature_control as temperature
from . import estimate_filter_media as filter_media
from . import estimate_filter_gravel as filter_gravel
from . import estimate_filter_valve as filter_valve
from . import estimate_uv as uv
from . import estimate_delivery as delivery
from . import estimate_rounding as rounding
from . import estimate_electrical as electrical

from pool_service.services.permissions import organization_accesses_for_user

COMMERCIAL_ROLES = frozenset({"owner", "admin", "manager"})
CALCULATOR_ROLES = COMMERCIAL_ROLES | {"installer"}
VARIANTS = {"economy": ("Эконом", "Aquaviva"), "standard": ("Стандарт", "Hayward"), "premium": ("Премиум", "IML")}
BLOCKS = {"construction": "Строительство чаши", "construction_materials": "Материалы для строительства чаши", "embedded": "Закладные элементы", "equipment": "Оборудование", "finish": "Отделка", "options": "Дополнительные работы"}
KINDS = {*lighting.ROLES, "uv", "thermostat", "filter_media", "filter_gravel", "filter_valve", "liner", "liner_corner", "plaster_component", "other", "work", "pump", "filter", "heater", "circulation_pump", "solenoid_valve", "treatment", "control_panel", "geotextile", *embedded.ROLES, *level_control.ROLES}
FINISHES = {
    "film": ("Плёнка ПВХ для бассейна (+15% запас)", "Монтаж и сварка плёнки ПВХ"),
    "tile": ("Плитка для бассейна (без запаса)", "Облицовка бассейна плиткой"),
    "mosaic": ("Мозаика для бассейна (без запаса)", "Облицовка бассейна мозаикой"),
}
FINISH_CHANGED = "Заменён тип отделки"
CENT = Decimal("0.01")
HEATING_TYPES = {"electric", "exchanger", "heatpump"}
HEATING_OFF = "Подогрев отключён"
ACCESSORIES = {"circulation_pump": "Циркуляционный насос первичного контура теплообменника",
               "solenoid_valve": "Электромагнитный клапан первичного контура теплообменника"}
DEFAULT_TABLE_LINKS = {key: key in {'bowl_work', 'bowl_materials', 'installation_work', 'extra_work'} for key in layout.IDS}


def normalize_table_links(raw):
    if not isinstance(raw, dict) or set(raw) - layout.IDS or any(not isinstance(value, bool) for value in raw.values()):
        raise EstimateInputError('Некорректная связь таблиц КП.')
    return {**DEFAULT_TABLE_LINKS, **raw}


def heating_types(inputs):
    return inputs.get("heating_types", [] if inputs["heating"] == "none" else [inputs["heating"]])


def row_heating_type(row, inputs):
    return row.get("heating_type") or (row.get("catalog") or {}).get("heater_type") or next(iter(heating_types(inputs)), "")


def ensure_heating_rows(snapshot, only_variant=None):
    """Add missing sources without reviving user exclusions or duplicating shared labor."""
    selected = heating_types(snapshot["inputs"])
    for key, variant in snapshot["variants"].items():
        if only_variant and key != only_variant:
            continue
        equipment = next(b for b in variant["blocks"] if b["id"] == "equipment")
        rows = [r for b in variant["blocks"] for r in b["rows"]]
        ids = {r["id"] for r in rows}
        additions = []
        for source in selected:
            if not any(r["kind"] == "heater" and row_heating_type(r, snapshot["inputs"]) == source for r in rows):
                row = make_row("heater_" + source, "Подогрев: подобрать мощность и модель", kind="heater")
                row["heating_type"] = source
                additions.append(row)
        for row in additions:
            base = row["id"]
            row["id"] = next((f"{base}_{n}" for n in range(100) if f"{base}_{n}" not in ids), "") if base in ids else base
            if not row["id"] or len(equipment["rows"]) >= 100:
                raise EstimateInputError("В блоке оборудования недостаточно места для нагрева.")
            ids.add(row["id"])
            equipment["rows"].append(row)
    sync_exchanger_accessories(snapshot, only_variant=only_variant, create=True)



def exchanger_count(row):
    count = Decimal(row["quantity"])
    return row["quantity"] if row["unit"] in {"шт.", "компл."} and count == count.to_integral_value() else None


def sync_exchanger_accessories(snapshot, *, only_variant=None, create=False):
    """One pair per exchanger row; quantities track that row unless manually edited."""
    if not snapshot.get("heating_accessories"):
        return
    for key, variant in snapshot["variants"].items():
        if only_variant and key != only_variant:
            continue
        equipment = next(b for b in variant["blocks"] if b["id"] == "equipment")
        rows = [r for b in variant["blocks"] for r in b["rows"]]
        physical_ids = {r["id"] for b in variant["blocks"] for r in b["rows"] if (not b["excluded"] and not r["excluded"]) or r["existing"]}
        parents = {r["id"]: r for r in rows if r["kind"] == "heater" and row_heating_type(r, snapshot["inputs"]) == "exchanger"}
        ids = {r["id"] for r in rows}
        if create and "exchanger" in heating_types(snapshot["inputs"]):
            for parent_id, parent in parents.items():
                for kind, name in ACCESSORIES.items():
                    if any(r["kind"] == kind and r.get("heating_parent") == parent_id for r in rows):
                        continue
                    unlinked = [r for r in rows if r["kind"] == kind and not r.get("heating_parent")]
                    if unlinked:
                        # A legacy pair can be bound only to one unambiguous exchanger.
                        # Preserve quantities/prices of manually selected historical equipment.
                        if len(parents) == len(unlinked) == 1 and not unlinked[0].get("heating_unbound"):
                            unlinked[0]["heating_parent"] = parent_id
                        continue
                    rid = kind if kind not in ids else next((f"{kind}_{n}" for n in range(100) if f"{kind}_{n}" not in ids), "")
                    if not rid or len(equipment["rows"]) >= 100:
                        raise EstimateInputError("В блоке оборудования недостаточно места для аксессуаров теплообменника.")
                    row = make_row(rid, name, quantity=exchanger_count(parent), basis="exchanger_quantity", kind=kind)
                    row["heating_parent"] = parent_id
                    equipment["rows"].append(row)
                    rows.append(row)
                    ids.add(rid)
        for row in rows:
            if (row["kind"] in ACCESSORIES and row.get("heating_unbound") and not row.get("heating_parent")
                    and row["auto_quantity"] and row["basis"] == "exchanger_quantity" and not row["existing"]):
                row["quantity"] = None
            if row["kind"] not in ACCESSORIES or not row.get("heating_parent") or row["existing"]:
                continue
            parent = parents.get(row["heating_parent"])
            active = (parent and parent["id"] in physical_ids
                      and "exchanger" in heating_types(snapshot["inputs"]))
            if not active and not row["excluded"]:
                row.update(excluded=True, reason=HEATING_OFF)
            elif active and row["excluded"] and row["reason"] == HEATING_OFF:
                row.update(excluded=False, reason="")
            if parent and row["auto_quantity"] and row["basis"] == "exchanger_quantity":
                row["quantity"] = exchanger_count(parent)


class EstimateInputError(ValueError):
    pass


def allowed_organizations(user, *, roles=CALCULATOR_ROLES):
    if not user or not user.is_authenticated or not user.is_active:
        return []
    # Explicit organization membership even for a superuser: no implicit tenant switch.
    return [a.organization for a in organization_accesses_for_user(user) if a.role in roles]


def number(value, label, *, minimum="0", maximum="1000000000", optional=False, places=3):
    if optional and value in (None, ""):
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)) or len(str(value)) > 40:
        raise EstimateInputError(f"{label}: требуется число.")
    try:
        result = Decimal(str(value).replace(",", "."))
        if not result.is_finite() or not Decimal(minimum) <= result <= Decimal(maximum):
            raise InvalidOperation
        return result if places is None else result.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        raise EstimateInputError(f"{label}: допустимо от {minimum} до {maximum}.") from None


def string(value, label, max_length=200, required=False):
    if not isinstance(value, str) or len(value) > max_length or (required and not value.strip()):
        raise EstimateInputError(f"{label}: заполните текст до {max_length} символов.")
    return value.strip()


def boolean(value):
    if not isinstance(value, bool):
        raise EstimateInputError("Некорректный переключатель.")
    return value


def normalize_inputs(raw):
    if not isinstance(raw, dict):
        raise EstimateInputError("Заполните параметры бассейна.")
    raw = dict(raw)
    if "heating_types" in raw:
        selected = raw["heating_types"]
        if not isinstance(selected, list) or len(selected) > 3 or any(not isinstance(x, str) or x not in HEATING_TYPES for x in selected) or len(set(selected)) != len(selected):
            raise EstimateInputError("Выберите от нуля до трёх разных типов нагрева.")
        raw["heating"] = selected[0] if selected else "none"
    data = {"title": string(raw.get("title", ""), "Название расчёта", required=True)}
    data['uv_enabled'] = boolean(raw.get('uv_enabled', False))
    if 'designer_takeoff' in raw:
        takeoff = designer.normalize(raw['designer_takeoff'])
        measured = designer.parameters(takeoff)
        data.update(measured, designer_takeoff=takeoff)
        raw.update(measured)
    else:
        for key, label, low, high in [
            ("length", "Длина", ".1", "100"), ("width", "Ширина", ".1", "100"),
            ("depth_start", "Глубина воды в начале", ".1", "10"), ("depth_end", "Глубина воды в конце", ".1", "10"),
            ("turnover_hours", "Время оборота воды", ".5", "24"),
        ]:
            data[key] = str(number(raw.get(key), label, minimum=low, maximum=high))
        for field, label in (("bowl_height", "Полная внутренняя высота чаши"), ("wall_thickness", "Толщина стен"), ("slab_thickness", "Толщина плиты")):
            if field in raw:
                data[field] = _optional(number(raw.get(field), label, optional=True, minimum=".001", maximum="10"))
        if 'freeboard' in raw:
            freeboard=number(raw.get('freeboard'),'Высота борта над водой',optional=True,minimum='0',maximum='3')
            data['freeboard']=str(freeboard) if freeboard is not None else None
            data['bowl_height']=str(Decimal(data['depth_start'])+freeboard) if freeboard is not None else None
            if data['bowl_height'] and Decimal(data['bowl_height'])>10:
                raise EstimateInputError('Полная высота чаши превышает 10 м.')
            raw['bowl_height']=data['bowl_height']
    data.update(construction.normalize(raw))
    data.update(delivery.normalize(raw))
    if data.get("bowl_height") and "designer_takeoff" not in data:
        if Decimal(data["depth_start"]) != Decimal(data["depth_end"]):
            raise EstimateInputError("Расчёт полной чаши пока поддерживает горизонтальное дно: глубины воды должны совпадать.")
        if Decimal(data["depth_start"]) > Decimal(data["bowl_height"]):
            raise EstimateInputError("Глубина воды не может превышать полную внутреннюю высоту чаши.")
    for field in ("primary_pump_connection", "primary_valve_connection"):
        if field in raw:
            data[field] = string(raw[field], "Присоединение первичного контура", 16)
            if data[field] not in primary.CONNECTIONS:
                raise EstimateInputError("Выберите присоединение первичного контура.")
    if "primary_medium" in raw:
        data["primary_medium"] = string(raw["primary_medium"], "Теплоноситель", 16)
        if data["primary_medium"] not in {"", "water", "glycol"}:
            raise EstimateInputError("Выберите теплоноситель.")
    for field, label, maximum in (("primary_temperature", "Температура теплоносителя", "200"), ("primary_delta", "Перепад температуры первичного контура", "100"), ("primary_flow", "Расход первичного контура", "1000"), ("primary_head", "Напор первичного контура", "100")):
        if field in raw:
            data[field] = _optional(number(raw[field], label, optional=True, minimum=".001", maximum=maximum))
    data.update(technology.normalize(raw))
    if raw.get("level_inlet_mode")=="automatic": data["level_inlet_mode"]="automatic"
    if 'drain_scheme' in raw:
        data['drain_scheme']=string(raw['drain_scheme'],'Назначение донного слива',20)
        if data['drain_scheme'] not in {'empty_only','suction','unknown'}: raise EstimateInputError('Выберите схему донного слива.')
    if 'light_color' in raw and raw['light_color']!='':
        data['light_color']=string(raw['light_color'],'Цвет освещения',10)
        if data['light_color'] not in {'white','rgb'}: raise EstimateInputError('Выберите белый свет или RGB.')
    if 'lighting' in raw:
        data['lighting'] = string(raw['lighting'], 'Освещение', 10)
        if data['lighting'] not in {'yes','no'}: raise EstimateInputError('Выберите наличие освещения.')
        light_limit = '1500' if data.get('designer_takeoff', {}).get('format') in designer.EDITABLE_FORMATS else '100'
        value = number(raw.get('light_count'), 'Число прожекторов', optional=True, minimum='1', maximum=light_limit, places=None)
        if value is not None and value != value.to_integral_value(): raise EstimateInputError('Число прожекторов должно быть целым.')
        data['light_count'] = str(value) if value is not None else None
    data["required_head"] = _optional(number(raw.get("required_head"), "Расчётный напор", optional=True, minimum=".1", maximum="100"))
    data["heating_power"] = _optional(number(raw.get("heating_power"), "Мощность подогрева", optional=True, minimum=".1", maximum="10000"))
    # Missing fields in old saved versions stay missing; never inject new assumptions.
    for key, label, low, high in (
        ("water_start", "Начальная температура воды", "0", "45"),
        ("water_target", "Нужная температура воды", "1", "45"),
        ("heating_hours", "Время прогрева", "1", "336"),
        ("heating_reserve", "Запас мощности", "0", "100"),
    ):
        data[key] = _optional(number(raw.get(key), label, optional=True, minimum=low, maximum=high))
    for key, default, label in (('skimmer_area', '25', 'Площадь на скиммер'), ('skimmer_flow', '5', 'Расход на скиммер'), ('inlet_flow', '3', 'Расход на форсунку')):
        data[key] = str(number(raw.get(key, default), label, minimum='.1', maximum='100'))
    data["finish"] = string(raw.get("finish", ""), "Отделка", 20)
    if data["finish"] not in {"", *FINISHES}:
        raise EstimateInputError("Выберите отделку: плёнка, плитка или мозаика.")
    for key, choices in {"location": {"indoor", "outdoor"}, "heating": {"none", "exchanger", "electric", "heatpump"}, "power": {"230", "400", "unknown"}}.items():
        if not isinstance(raw.get(key), str) or raw[key] not in choices:
            raise EstimateInputError(f"Выберите значение поля {key}.")
        data[key] = raw[key]
    if "heating_types" in raw:
        data["heating_types"] = raw["heating_types"][:]
    data["address"] = string(raw.get("address", ""), "Место установки", 300)
    data["notes"] = string(raw.get("notes", ""), "Примечание", 1000)
    if data["heating"] != "none" and not data["heating_power"] and data["water_start"] is not None and data["water_target"] is not None and Decimal(data["water_target"]) <= Decimal(data["water_start"]):
        raise EstimateInputError("Для прогрева нужная температура должна быть выше начальной.")
    return data


def geometry(data):
    if data.get('designer_takeoff'):
        return designer.metrics(data['designer_takeoff'])
    length, width, d1, d2, hours = (Decimal(data[k]) for k in ("length", "width", "depth_start", "depth_end", "turnover_hours"))
    average = (d1 + d2) / 2
    floor = (length * length + (d2 - d1) ** 2).sqrt() * width
    finish_area = floor + 2 * length * average + width * (d1 + d2)
    if data.get("bowl_height"):
        height = Decimal(data["bowl_height"])
        perimeter = 2 * (length + width)
        area = length * width + perimeter * height + (technology.band_area(data) or Decimal(0))
        metrics = {"volume": length * width * average, "surface": length * width,
                   "perimeter": perimeter, "finish_area": area,
                   "finish_net": Decimal(embedded.ceil_quantity(area)),
                   "finish_stock": Decimal(embedded.ceil_quantity(area * Decimal("1.15"))),
                   "required_flow": length * width * average / hours}
        if data.get("wall_thickness") and data.get("slab_thickness"):
            wall, slab = Decimal(data["wall_thickness"]), Decimal(data["slab_thickness"])
            outer_length, outer_width = length + 2 * wall, width + 2 * wall
            ring = outer_length * outer_width - length * width
            slab_volume, wall_volume = outer_length * outer_width * slab, ring * height
            metrics.update(outer_length=outer_length, outer_width=outer_width,
                           outer_perimeter=2 * (outer_length + outer_width), top_ring=ring,
                           slab_concrete=slab_volume, wall_concrete=wall_volume,
                           concrete_total=slab_volume + wall_volume)
        # Preserve exact areas before ceil. Rounded display values must never feed quantities.
        return {key: format(value, "f") for key, value in metrics.items()}
    return {key: str(value.quantize(Decimal(".001"), rounding=ROUND_HALF_UP)) for key, value in {
        "volume": length * width * average, "surface": length * width,
        "perimeter": 2 * (length + width), "finish_area": finish_area,
        "finish_net": Decimal(embedded.ceil_quantity(finish_area)),
        "finish_stock": Decimal(embedded.ceil_quantity(finish_area * Decimal("1.15"))),
        "required_flow": length * width * average / hours,
    }.items()}


def _optional(value):
    return str(value) if value is not None else None


def heating_requirement(inputs):
    """First-heating energy, with an explicit user reserve; not a heat-loss model.

    P = 1.16 * V * delta-T / hours. Pahlen electric-heater sizing formula.
    Nominal heat-pump/exchanger output still needs checking at the site conditions.
    """
    if inputs["heating"] == "none":
        return {"mode": "none", "power": None}
    if inputs.get("heating_power"):
        return {"mode": "manual", "power": inputs["heating_power"]}
    keys = ("water_start", "water_target", "heating_hours", "heating_reserve")
    if any(inputs.get(k) is None for k in keys):
        return {"mode": "incomplete", "power": None}
    start, target, hours, reserve = (Decimal(inputs[k]) for k in keys)
    volume = Decimal(inputs["designer_takeoff"]["geometry"]["volume"]) if inputs.get("designer_takeoff") else (
        Decimal(inputs["length"]) * Decimal(inputs["width"]) * (Decimal(inputs["depth_start"]) + Decimal(inputs["depth_end"])) / 2)
    location_factor = Decimal("1.5") if inputs["location"] == "outdoor" else Decimal(1)
    power = Decimal("1.16") * volume * (target - start) / hours * (1 + reserve / 100) * location_factor
    return {"mode": "estimated", "power": str(power.quantize(Decimal(".001"), rounding=ROUND_UP))}


def price_summary(snapshot):
    """Conservative date for active, unchanged catalogue prices in all three CPs.

    Searching newer products must not relabel the prices of a saved estimate.
    Also usable on legacy snapshots without re-evaluating historical totals.
    """
    dates, manual = [], False
    for variant in snapshot["variants"].values():
        for block in variant["blocks"]:
            for row in block["rows"]:
                if block["excluded"] or row["excluded"] or row["existing"] or row["price"] is None or Decimal(row["price"]) <= 0:
                    continue
                origin = row.get("catalog")
                if not origin or Decimal(row["price"]) != Decimal(origin["price"]):
                    manual = True
                    continue
                dates.append(datetime.fromisoformat(origin["checked_at"]))
    return {"checked_at": min(dates).isoformat() if dates else None,
            "mixed": len({d.date() for d in dates}) > 1, "manual": manual}


def finish_rows(finish, metrics, variant="economy", include_works=True):
    names = FINISHES.get(finish, ("Материал отделки (без запаса)", "Работы по отделке"))
    rows = []
    for key, name in zip(('finish_material', 'finish_work'), names):
        basis = 'finish_stock' if finish == 'film' and key == 'finish_material' else 'finish_net'
        qty = embedded.ceil_quantity(metrics[basis])
        if basis == 'finish_stock' and 'liner_cut_area' in metrics:
            name, basis = 'Основная плёнка ПВХ по раскрою', 'liner_cut_area'
            qty = metrics[basis]
        rows.append(make_row(key, name, 'м²', qty, basis))
    if finish == 'film':
        rows.append(make_row('finish_geotextile', 'Геотекстиль под плёнку (+15% запас)', 'м²', embedded.ceil_quantity(metrics['finish_stock']), 'finish_stock', 'geotextile'))
        if Decimal(metrics.get('liner_grip_area', '0')) > 0:
            rows.append(make_row('finish_grip', 'Противоскользящая плёнка на проступи по раскрою', 'м²',
                                 metrics['liner_grip_area'], 'liner_grip_area'))
        if Decimal(metrics.get('liner_strip_length', '0')) > 0:
            rows.append(make_row('finish_fixing_strip', 'Плоская крепёжная полоса ПВХ для плёнки', 'пог. м',
                                 metrics['liner_strip_length'], 'liner_strip_length'))
    for row in rows:
        row["finish_type"] = finish
    works.identify(rows[1])
    rows[1]["price"] = works.finish_rate(finish, variant) if include_works else None
    return rows + (works.finish_extras(finish, metrics, variant) if include_works else [])


def change_finish(snapshot, finish, replace=True):
    """Keep previous material/rate as reversible excluded rows, never reuse its price."""
    for variant_key, variant in snapshot["variants"].items():
        block = next(b for b in variant["blocks"] if b["id"] == "finish")
        for row in block["rows"] if replace else []:
            managed = row.get("finish_type") or re.fullmatch(r"finish_(?:material|work|geotextile)(?:_(?:film|tile|mosaic)?_\d+)?", row["id"])
            if managed and row.get("finish_type", "") != finish and not row["excluded"] and not row["existing"]:
                row.update(excluded=True, reason=FINISH_CHANGED)
            elif row.get("finish_type") == finish and row["excluded"] and row["reason"] == FINISH_CHANGED:
                row.update(excluded=False, reason="")
        for original in finish_rows(finish, geometry(snapshot["inputs"]), variant_key, include_works=bool(snapshot.get("works_catalog"))):
            base = original["id"]
            # A manually excluded row of this type remains excluded, without a duplicate.
            if any(r.get("finish_type") == finish and (r["id"] == base or r["id"].startswith(base + "_")) for r in block["rows"]):
                continue
            ids = {r["id"] for b in variant["blocks"] for r in b["rows"]}
            original["id"] = next((f"{base}_{finish}_{n}" for n in range(100) if f"{base}_{finish}_{n}" not in ids), "")
            if not original["id"] or len(block["rows"]) >= 100:
                raise EstimateInputError("В блоке отделки недостаточно места для новых позиций.")
            block["rows"].append(original)


def update_construction_quantities(snapshot):
    if snapshot.get("construction_version") == 1: return
    metrics = geometry(snapshot["inputs"])
    if "concrete_total" not in metrics:
        return
    for variant in snapshot["variants"].values():
        for block in variant["blocks"]:
            for row in block["rows"]:
                untouched_material = (row["id"] == "bowl_material" and row["name"] == "Материалы для чаши"
                                      and row["price"] is None and not row["model"] and not row.get("selection_locked")
                                      and Decimal(row["quantity"] or 0) == 1 and not row["auto_quantity"]
                                      and row["kind"] == "other" and row["unit"] == "компл.")
                empty_work = (row.get("work_code") == "bowl_concrete" and row["quantity"] is None
                              and row["kind"] == "work" and row["unit"] == "м³" and not row.get("selection_locked"))
                if (untouched_material or empty_work) and not row["existing"]:
                    row.update(basis="concrete_total", auto_quantity=True, unit="м³")
                    if untouched_material:
                        row["name"] = "Бетон чаши: плита и стены (общее округление)"
                if row["basis"] == "concrete_total" and row["auto_quantity"] and not row["existing"]:
                    row["quantity"] = embedded.ceil_quantity(metrics["concrete_total"])
                    row["quantity_stale"] = False


def make_row(key, name, unit="компл.", quantity="1", basis="", kind="other", brand=""):
    return {"id": key, "name": name, "unit": unit, "quantity": quantity, "price": None,
            "basis": basis, "auto_quantity": bool(basis), "kind": kind, "brand": brand, "model": "",
            "excluded": False, "reason": "", "existing": False,
            "specs": {"flow": None, "head": None, "filter_flow": None, "backwash_flow": None}}


def generate(raw):
    # Defaults belong only to new calculations; normalize/load never inject them.
    if isinstance(raw, dict):
        raw = delivery.defaults(raw)
        if raw.get('construction_scheme') != 'legacy':
            raw=construction.defaults(raw)
            if 'freeboard' not in raw and 'bowl_height' not in raw: raw['freeboard']='.15'
        raw = technology.fresh_defaults({"wall_thickness": "0.20", "slab_thickness": "0.20", **raw})
    inputs = normalize_inputs(raw)
    metrics = geometry(inputs)
    package = inputs.get("construction_scheme") == "package"
    variants = {}
    for key, (_, brand) in VARIANTS.items():
        from .estimate_auxiliary import TITLES, treatment_title
        rowsets = {
            "construction": [] if package else [make_row("bowl_material", "Материалы для чаши")],
            "construction_materials": [],
            "embedded": [make_row("embedded_work", "Установка закладных элементов и обвязка", kind="work")],
            "equipment": [make_row("pump", "Фильтрационный насос", kind="pump", brand=brand), make_row("filter", "Фильтр", kind="filter", brand=brand),
                          make_row("treatment", treatment_title(key), kind="treatment"),
                          make_row("control_panel", TITLES["control_panel"], kind="control_panel"),
                          make_row("piping", "ПВХ-обвязка: трубы и фитинги — комплект по спецификации"),
                          make_row("equipment_work", "Монтаж и пусконаладка")],
            "finish": finish_rows(inputs["finish"], metrics, key),
            "options": [],
        }
        if inputs["heating"] != "none":
            row = make_row("heater", "Подогрев: подобрать мощность и модель", kind="heater")
            row["heating_type"] = heating_types(inputs)[0]
            rowsets["equipment"].insert(2, row)
        variants[key] = {"embedded_profile": embedded.DEFAULTS[key], "blocks": [{"id": bid, "title": title, "excluded": False, "reason": "", "rows": rowsets[bid]} for bid, title in BLOCKS.items() if package or bid != construction.MATERIAL_BLOCK]}
    result = {"schema": 1, "inputs": inputs, "variants": variants, "table_links": dict(DEFAULT_TABLE_LINKS), "geometry": metrics, "heating_accessories": 1, "level_system": 1, "level_shared_inlet": 1, "auxiliary_version": 1, "plaster_systems": 1, "visible_rounding": 1}
    if package: result.update(construction_version=1, construction_quantity_version=2)
    designer.add_rows(result)
    ensure_heating_rows(result)
    works.add_works(result, fresh=True)
    technology.initialize_fresh(result)
    update_construction_quantities(result)
    technology.apply(result, create=True)
    embedded.ensure_rows(result)
    embedded.update_quantities(result)
    level_control.sync(result, create=True)
    if package: construction.initialize(result)
    plaster_systems.apply(result, create=True)
    pvc.initialize(result)
    lighting.sync(result, create=True)
    installation.initialize(result)
    corner.initialize(result)
    electrical.initialize(result)
    consumables.initialize(result)
    temperature.initialize(result)
    filter_media.initialize(result)
    filter_gravel.initialize(result)
    filter_valve.initialize(result)
    uv.initialize(result)
    delivery.initialize(result)
    result["level_shared_quantity_version"]=2
    finishing_work.initialize(result)
    return evaluate(result)


def normalize_catalog(raw):
    if raw is None:
        return None
    from .estimate_catalog import safe_shop_url, safe_image_url
    if not isinstance(raw, dict) or not re.fullmatch(r"\d{1,12}", str(raw.get("id", ""))):
        raise EstimateInputError("Некорректная ссылка на товар каталога.")
    url = safe_shop_url(raw.get("url"))
    if not url or raw.get("selection") not in ("auto", "manual") or raw.get("power") not in ("230", "400", "unknown") or raw.get("heater_type") not in ("", "exchanger", "electric", "heatpump"):
        raise EstimateInputError("Некорректные данные товара магазина.")
    result = {"id": str(raw["id"]), "url": url, "selection": raw["selection"], "power": raw["power"], "heater_type": raw["heater_type"]}
    if raw.get('strip_sale_unit') in ('metre', 'piece'):
        result['strip_sale_unit'] = raw['strip_sale_unit']
    from .estimate_fitting_facts import SOURCE
    result['specification_note'] = string(raw.get('specification_note', ''), 'Источник характеристик', 1000)
    result['specification_source'] = SOURCE if raw.get('specification_source') == SOURCE else ''
    result["level_control"] = string(raw.get("level_control", "unknown"), "Комплектация регулятором уровня", 20)
    if result["level_control"] not in level_control.STATES:
        raise EstimateInputError("Некорректная комплектация регулятором уровня.")
    result['level_scheme'] = string(raw.get('level_scheme', ''), 'Схема регулятора', 30)
    result['specification_conflict'] = boolean(raw.get('specification_conflict', False))
    skus = raw.get('level_regulator_skus', [])
    if result['level_scheme'] not in {'', 'external_float'} or not isinstance(skus, list) or len(skus) > 30 or any(not isinstance(s, str) or not re.fullmatch(r'\d{1,12}', s) for s in skus):
        raise EstimateInputError('Некорректные характеристики системы уровня.')
    result['level_regulator_skus'] = skus[:]
    result['level_data_issue'] = string(raw.get('level_data_issue', ''), 'Проверка линии уровня', 20)
    if result['level_data_issue'] not in {'', 'unknown', 'conflict'}:
        raise EstimateInputError('Некорректная проверка линии уровня.')
    from .estimate_catalog_params import HYDRAULICS, diameter
    for key in ('purpose', 'passage', 'connection', 'diameter'):
        value = string(raw.get('level_' + key, ''), 'Характеристика линии уровня', 40)
        if value and (diameter(value) != value if key == 'diameter' else value not in HYDRAULICS[key].values()):
            raise EstimateInputError('Некорректная характеристика линии уровня.')
        result['level_' + key] = value

    result['body_family'] = string(raw.get('body_family', ''), 'Семейство материала корпуса', 20)
    denied = raw.get('lining_denied', [])
    if result['body_family'] not in {'','plastic','steel','other_metal'} or not isinstance(denied, list) or len(denied) > 2 or any(x not in ('film','concrete') for x in denied):
        raise EstimateInputError('Некорректные ограничения материала/отделки.')
    result['lining_denied'] = denied[:]
    from .estimate_inlet_taxonomy import normalize as normalize_inlet_taxonomy
    result['inlet_taxonomy'] = normalize_inlet_taxonomy(raw.get('inlet_taxonomy'))
    from .estimate_pump_facts import normalize as normalize_pump_facts
    result['pump_facts'] = normalize_pump_facts(raw.get('pump_facts'))
    from .estimate_filter_facts import normalize as normalize_filter_facts
    result['filter_facts'] = normalize_filter_facts(raw.get('filter_facts'))
    result['filter_valve'] = normalize_filter_facts(raw.get('filter_valve'))
    from .estimate_availability import normalize as normalize_availability
    result['availability'] = normalize_availability(raw.get('availability'))
    result["filtration"] = None if raw.get("filtration") is None else boolean(raw["filtration"])
    result["heater_purpose_note"] = string(raw.get("heater_purpose_note", ""), "Назначение нагревателя", 300)
    from .estimate_auxiliary import normalize_facts
    from .estimate_geotextile import normalize as normalize_geotextile
    result["lighting"] = lighting.normalize(raw.get("lighting"))
    result["auxiliary"] = normalize_facts(raw.get("auxiliary"))
    result['temperature'] = temperature.normalize(raw.get('temperature'))
    result['filter_loading'] = filter_media.normalize(raw.get('filter_loading'), loading=True)
    result['filter_media'] = filter_media.normalize(raw.get('filter_media'))
    from .estimate_liner_facts import normalize as normalize_liner
    result['liner'] = normalize_liner(raw.get('liner'))
    from .estimate_plaster_catalog import normalize as normalize_plaster
    result['plaster_product']=normalize_plaster(raw.get('plaster_product'))
    if raw.get('material_source_price') is not None:
        result['material_source_price']=str(number(raw['material_source_price'],'Цена упаковки Litokol',minimum='.01',places=2))
    result["geotextile"] = normalize_geotextile(raw.get("geotextile"))
    result["image"] = safe_image_url(raw.get("image", ""))
    options = raw.get("power_options", [raw["power"]] if raw["power"] != "unknown" else [])
    if not isinstance(options, list) or len(options) > 2 or any(p not in ("230", "400") for p in options) or len(set(options)) != len(options):
        raise EstimateInputError("Некорректные варианты питания товара.")
    result["power_options"] = options[:]
    result["titanium"] = boolean(raw.get("titanium", False))
    result['embedded_role'] = string(raw.get('embedded_role', ''), 'Тип закладной', 20)
    result['material'] = string(raw.get('material', ''), 'Материал закладной', 20)
    lining = raw.get('lining', [])
    if result['embedded_role'] not in {'', *embedded.ROLES} or result['material'] not in {'', 'plastic', 'steel304', 'steel316'} or not isinstance(lining, list) or len(lining) > 2 or any(x not in ('film', 'concrete') for x in lining):
        raise EstimateInputError('Некорректные характеристики закладной.')
    result['lining'] = lining[:]
    for field, limit in (("checked_at", 50), ("feed_date", 50), ("sku", 80)):
        result[field] = string(raw.get(field, ""), field, limit)
    try:
        if datetime.fromisoformat(result["checked_at"]).tzinfo is None:
            raise ValueError
    except ValueError:
        raise EstimateInputError("Некорректная дата получения цены магазина.") from None
    result["price"] = str(number(raw.get("price"), "Цена магазина", minimum=".01", places=2))
    for field in ("nominal_flow", "heating_power"):
        result[field] = _optional(number(raw.get(field), "Характеристика магазина", minimum=".001", maximum="100000", optional=True))
    if result.get('heater_type') == 'heatpump':
        from .estimate_heat_pump_rating import normalize_rating
        rating = normalize_rating(raw.get('pool_heat_pump_rating'), result['sku'])
        if rating:
            result['pool_heat_pump_rating'] = rating
    if raw.get('roll_area') is not None or raw.get('roll_price') is not None:
        from .estimate_liner import ROLLS
        fact = ROLLS.get(result['sku'])
        known = (result['liner'].get('area') or (fact[1] if fact else None)) if not result['liner'].get('conflict') else None
        if result['geotextile'].get('price_unit')=='roll': known=result['geotextile'].get('area')
        if not known or number(raw.get('roll_area'), 'Площадь рулона', minimum='.001', maximum='100000', places=None) != Decimal(known):
            raise EstimateInputError('Неподтверждённая площадь рулона.')
        result['roll_area'] = str(known)
        result['roll_price'] = str(number(raw.get('roll_price'), 'Цена рулона', minimum='.01', places=2))
    for field in ("available", "missing"):
        result[field] = boolean(raw.get(field, False))
    return result


def normalize_snapshot(raw):
    if not isinstance(raw, dict) or raw.get("schema") != 1:
        raise EstimateInputError("Неизвестный формат расчёта.")
    result = {"schema": 1, "inputs": normalize_inputs(raw.get("inputs")), "variants": {}, "works_catalog": 1 if raw.get("works_catalog") == 1 else 0, "heating_accessories": 1 if raw.get("heating_accessories") == 1 else 0}
    result['table_links'] = normalize_table_links(raw.get('table_links', {}))
    if raw.get('visible_rounding') == 1: result['visible_rounding'] = 1
    if 'documents' in raw:
        from .estimate_documents import normalize as normalize_documents
        result['documents'] = normalize_documents(raw['documents'])
    if raw.get("construction_version") == 1: result["construction_version"] = 1
    if raw.get('pvc_rate_version') == 2: result['pvc_rate_version'] = 2
    if raw.get('temperature_control_version') == 1: result['temperature_control_version'] = 1
    if raw.get('filter_media_version') == 1: result['filter_media_version'] = 1
    if raw.get('filter_gravel_version') == 1: result['filter_gravel_version'] = 1
    if raw.get('filter_valve_version') == 1: result['filter_valve_version'] = 1
    if raw.get('uv_version') == 1: result['uv_version'] = 1
    if raw.get('delivery_version') == 1: result['delivery_version'] = 1
    if result.get("construction_version") and raw.get("construction_quantity_version") in (1, 2):
        result["construction_quantity_version"] = raw["construction_quantity_version"]
    expected_blocks=set(BLOCKS) if result.get("construction_version") else set(BLOCKS)-{construction.MATERIAL_BLOCK}
    if raw.get("level_shared_quantity_version")==2: result["level_shared_quantity_version"]=2
    if raw.get("level_system") == 1:
        result["level_system"] = 1
    for marker in ("level_shared_inlet", "auxiliary_version", "plaster_systems", "pvc_area_version", "embedded_installation_version", "liner_corner_version", "installation_services_version", "consumables_version", "finishing_work_version", "electrical_version"):
        if raw.get(marker) == 1: result[marker] = 1
    if result.get("plaster_systems") == 1:
        initialized = raw.get("plaster_initialized", [])
        if not isinstance(initialized, list) or any(not isinstance(tier, str) or tier not in VARIANTS for tier in initialized):
            raise EstimateInputError("Некорректный состав систем штукатурки.")
        result["plaster_initialized"] = sorted(set(initialized))
    if raw.get("technology_version") == 1:
        result["technology_version"] = 1
    variants = raw.get("variants")
    if not isinstance(variants, dict) or set(variants) != set(VARIANTS):
        raise EstimateInputError("В расчёте должны быть три варианта.")
    for key in VARIANTS:
        variant = variants[key]
        blocks = variant.get("blocks") if isinstance(variant, dict) else None
        if not isinstance(blocks, list) or len(blocks) != len(expected_blocks):
            raise EstimateInputError("Некорректный состав блоков.")
        block_ids, row_ids, cleaned = set(), set(), []
        for block in blocks:
            if not isinstance(block, dict) or not isinstance(block.get("id"), str) or block["id"] not in expected_blocks or block["id"] in block_ids:
                raise EstimateInputError("Некорректный блок.")
            block_ids.add(block["id"])
            rows = block.get("rows")
            if not isinstance(rows, list) or len(rows) > 100:
                raise EstimateInputError("В блоке допускается до 100 строк.")
            clean = {"id": block["id"], "title": BLOCKS[block["id"]], "excluded": boolean(block.get("excluded")), "reason": string(block.get("reason", ""), "Причина исключения", 300), "rows": []}
            for row in rows:
                if not isinstance(row, dict):
                    raise EstimateInputError("Некорректная строка.")
                rid = row.get("id")
                if not isinstance(rid, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", rid) or rid in row_ids:
                    raise EstimateInputError("Строки должны иметь уникальные идентификаторы.")
                row_ids.add(rid)
                if not isinstance(row.get("kind"), str) or row["kind"] not in KINDS or not isinstance(row.get("basis", ""), str) or row.get("basis", "") not in {"", "contact_work", "filter_load", "filter_valve", "lighting", "liner_corner", "finish_area", "finish_net", "finish_stock", *designer.LINER_BASES, "surface", "perimeter", "volume", "concrete_total", "exchanger_quantity", "embedded_work", "level_system", *embedded.ROLES, *technology.BASES, *construction.BASES, *delivery.BASES, *plaster_systems.BASES}:
                    raise EstimateInputError("Некорректный тип строки.")
                item = {"id": rid, "kind": row["kind"], "basis": row.get("basis", "")}
                item["filter_parent"] = string(row.get("filter_parent", ""), "Связанный фильтр", 64)
                item["heating_parent"] = string(row.get("heating_parent", ""), "Связанный теплообменник", 64)
                item["heating_type"] = string(row.get("heating_type", ""), "Тип нагрева строки", 20)
                if item["heating_type"] not in {"", *HEATING_TYPES}:
                    raise EstimateInputError("Некорректный тип нагрева строки.")
                item['embedded_role'] = string(row.get('embedded_role', ''), 'Тип закладной', 20)
                item['embedded_profile'] = string(row.get('embedded_profile', ''), 'Комплектация закладной', 30)
                if item['embedded_role'] not in {'', *embedded.ROLES} or item['embedded_profile'] not in {'', *embedded.PROFILES}:
                    raise EstimateInputError('Некорректная комплектация закладной.')
                item["finish_type"] = string(row.get("finish_type", ""), "Тип отделки", 20)
                if cut := estimate_liner.cut_requirement(result['inputs'].get('designer_takeoff'), item):
                    item['cut_roll'] = cut
                if item["finish_type"] not in {"", *FINISHES}:
                    raise EstimateInputError("Некорректный тип отделки строки.")
                for field, limit in (("name", 200), ("unit", 20), ("brand", 80), ("model", 120), ("reason", 300), ("rate_source", 300), ("selection_note", 1000), ("catalog_review_note", 1000), ("delivery_computed_note", 1000)):
                    item[field] = string(row.get(field, ""), field, limit, required=field in {"name", "unit"})
                for field in ("excluded", "existing", "auto_quantity", "selection_locked", "quantity_stale", "heating_unbound", "level_managed", "unit_price_manual", "construction_price_suspended", "pvc_price_suspended", "consumables_price_suspended", "material_price_suspended", "media_sand_mass_fallback", "electrical_managed", "electrical_price_suspended"):
                    item[field] = boolean(row.get(field, False))
                if item["heating_parent"]:
                    item["heating_unbound"] = False
                item['level_status'] = string(row.get('level_status', 'unknown'), 'Комплектация уровня', 20)
                item['level_evidence'] = string(row.get('level_evidence', ''), 'Источник комплектации уровня', 500)
                if item['level_status'] not in level_control.STATES or (item['level_status'] != 'unknown' and not item['level_evidence'].strip()):
                    raise EstimateInputError('Укажите источник подтверждения комплектации регулятором уровня.')
                item["work_code"] = string(row.get("work_code", ""), "Код работы", 80)
                works.identify(item)
                # Package quantities are exact geometry results. Turning off auto
                # must not round that saved quantity and silently change the charge.
                quantity_places = None if (result.get("construction_version") and item["basis"] in construction.BASES or item["basis"] in designer.LINER_BASES) else 3
                raw_quantity = row.get("quantity")
                strip_piece = item['basis'] == 'liner_strip_length' and corner.strip_unit(item['unit']) == 'piece'
                if strip_piece:
                    item['unit'] = 'шт.'
                if item['basis'] == 'liner_strip_length' and item['auto_quantity'] and not item['existing']:
                    if corner.strip_unit(item['unit']) != 'metre':
                        raise EstimateInputError('Автоматическое количество полосы задано в погонных метрах. Для отрезков укажите количество вручную.')
                    raw_quantity = ((result['inputs'].get('designer_takeoff') or {}).get('liner') or {}).get('strip_length')
                if item.get('cut_roll') and item['auto_quantity'] and not item['existing']:
                    if item['unit'] != 'м²':
                        raise EstimateInputError('Автоматическое количество плёнки по раскрою задаётся в м².')
                    raw_quantity = result['inputs']['designer_takeoff']['liner'][item['cut_roll']['layer']]['area']
                item["quantity"] = _optional(number(raw_quantity, "Количество", minimum="0", maximum="1000000", places=quantity_places, optional=item["kind"] in {"work", "filter_media", "filter_gravel", "filter_valve", *lighting.ROLES} or item["basis"] in {"concrete_total", "exchanger_quantity", "liner_corner", "contact_work", *technology.BASES, *construction.BASES, *plaster_systems.BASES}))
                if strip_piece or (boolean(row.get("quantity_edited", False)) and not item["auto_quantity"] and re.fullmatch(r"(?:шт\.?|компл\.?|комплект(?:а|ов)?|упак\.?|пара|пар)", item["unit"], re.IGNORECASE)):
                    entered = number(row.get("quantity"), "Количество", maximum="1000000", optional=True, places=None)
                    if entered is not None and entered != entered.to_integral_value():
                        raise EstimateInputError("Укажите целое количество для штучной позиции.")
                item["price"] = _optional(number(row.get("price"), "Цена", optional=True, places=2))
                item["pvc_computed_price"] = _optional(number(row.get("pvc_computed_price"), "Расчётная цена ПВХ", optional=True, places=2))
                item["electrical_computed_price"] = _optional(number(row.get("electrical_computed_price"), "Цена электрооборудования", optional=True, places=2))
                item["consumables_computed_price"] = _optional(number(row.get("consumables_computed_price"), "Расчётная цена расходных материалов", optional=True, places=2))
                if result.get("level_shared_inlet"):
                    from .estimate_level_shared import normalize_row_split
                    normalize_row_split(item, row)
                specs = row.get("specs", {})
                if not isinstance(specs, dict):
                    raise EstimateInputError("Некорректные характеристики.")
                item["specs"] = {field: _optional(number(specs.get(field), "Характеристика оборудования", minimum=".001", maximum="100000", optional=True)) for field in ("flow", "head", "filter_flow", "backwash_flow")}
                item['construction_price'] = construction.normalize_price(row.get('construction_price'))
                item['construction_computed_price'] = _optional(number(row.get('construction_computed_price'),'Расчётная цена комплекта',optional=True,places=2))
                item['handling_mode'] = string(row.get('handling_mode','unknown'),'Способ разгрузки',20)
                if item['handling_mode'] not in ('unknown','manual','mechanized','none'):
                    raise EstimateInputError('Выберите способ разгрузки.')
                item['handling_mass'] = _optional(number(row.get('handling_mass'),'Масса для ПРР, т',optional=True,minimum='0',maximum='1000000'))
                item["catalog"] = normalize_catalog(row.get("catalog"))
                if item["catalog"] and (issue := corner.strip_price_issue(item, item["catalog"])):
                    raise EstimateInputError(issue)
                clean["rows"].append(item)
            cleaned.append(clean)
        profile = string(variant.get('embedded_profile', embedded.DEFAULTS[key]), 'Комплектация закладных', 30)
        if profile not in embedded.PROFILES:
            raise EstimateInputError('Выберите комплектацию закладных.')
        result["variants"][key] = {"blocks": cleaned, 'embedded_profile': profile}
        result["variants"][key]["view_order"]=layout.normalize_order(variant.get("view_order",{}),row_ids)
        media_parents=variant.get('filter_media_parents',[])
        if not isinstance(media_parents,list) or len(media_parents)>100 or any(not isinstance(x,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}',x) for x in media_parents):
            raise EstimateInputError('Некорректный состав загрузки фильтров.')
        result['variants'][key]['filter_media_parents']=list(dict.fromkeys(media_parents))
        gravel_parents=variant.get('filter_gravel_parents',{})
        if not isinstance(gravel_parents,dict) or len(gravel_parents)>100 or any(
                not isinstance(pid,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}',pid)
                or not isinstance(value,str) or not re.fullmatch(r'\d{0,12}:(?:yes|no|unknown)',value)
                for pid,value in gravel_parents.items()):
            raise EstimateInputError('Некорректный состав гравийной загрузки фильтров.')
        result['variants'][key]['filter_gravel_parents']=dict(gravel_parents)
        result['variants'][key]['filter_gravel_active']=boolean(variant.get('filter_gravel_active',False))
        gravel_deleted=variant.get('filter_gravel_deleted',{})
        if not isinstance(gravel_deleted,dict) or len(gravel_deleted)>100 or any(
                not isinstance(pid,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}',pid)
                or not isinstance(value,str) or not re.fullmatch(r'\d{1,12}',value)
                for pid,value in gravel_deleted.items()):
            raise EstimateInputError('Некорректный список удалённых гравийных позиций.')
        result['variants'][key]['filter_gravel_deleted']=dict(gravel_deleted)
        valve_parents = variant.get('filter_valve_parents', {})
        if not isinstance(valve_parents, dict) or len(valve_parents) > 100 or any(
                not isinstance(pid, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', pid)
                or not isinstance(value, str) or not re.fullmatch(r'\d{0,12}:(?:yes|no|unknown)', value)
                for pid, value in valve_parents.items()):
            raise EstimateInputError('Некорректный состав клапанов фильтров.')
        result['variants'][key]['filter_valve_parents'] = dict(valve_parents)
        result['variants'][key]['filter_valve_active'] = boolean(variant.get('filter_valve_active', False))
        result['variants'][key]['uv_initialized'] = boolean(variant.get('uv_initialized', False))
        result['variants'][key]['delivery_initialized'] = boolean(variant.get('delivery_initialized', False))
        initialized=variant.get('thermostat_parents',[])
        if not isinstance(initialized,list) or len(initialized)>100 or any(not isinstance(x,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}',x) for x in initialized):
            raise EstimateInputError('Некорректный состав термостатов.')
        result['variants'][key]['thermostat_parents']=list(dict.fromkeys(initialized))
        if variant.get("contact_work_initialized") is True: result["variants"][key]["contact_work_initialized"]=True
        if variant.get("liner_corner_initialized") is True: result["variants"][key]["liner_corner_initialized"]=True
        if variant.get("light_controller_initialized") is True: result["variants"][key]["light_controller_initialized"]=True
        if variant.get("lighting_initialized") is True: result["variants"][key]["lighting_initialized"]=True
        if result.get("level_shared_inlet"):
            link = string(variant.get("level_inlet_row_id", ""), "Форсунка линии уровня", 64)
            if link and not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", link):
                raise EstimateInputError("Некорректная связь форсунки уровня.")
            result["variants"][key].update(level_inlet_row_id=link, level_inlet_link_manual=boolean(variant.get("level_inlet_link_manual", False)))
    return result


def evaluate(raw):
    """Recompute derived fields on the server; never trust client totals/warnings."""
    from .estimate_compatibility import annotate
    result = normalize_snapshot(raw)
    sync_exchanger_accessories(result)
    result["geometry"] = geometry(result["inputs"])
    result["geometry"].update(technology.apply(result))
    construction.sync(result)
    delivery.sync(result)
    plaster_warnings = plaster_systems.apply(result)
    pvc.apply(result)
    electrical.apply(result)
    consumables.apply(result)
    temperature.sync(result)
    filter_media.sync(result)
    filter_gravel.sync(result)
    filter_valve.sync(result)
    uv.sync(result)
    lighting.sync(result)
    result["technology"] = technology.summary(result["inputs"])
    result["heating"] = heating_requirement(result["inputs"])
    embedded.update_quantities(result)
    level_control.sync(result)
    installation.apply(result)
    corner.sync(result)
    finishing_work.sync(result)
    from .estimate_plaster_catalog import suspend as suspend_material_prices
    suspend_material_prices(result)
    result["prices"] = price_summary(result)
    for key, variant in result["variants"].items():
        total, missing, models, missing_quantities = Decimal(0), 0, 0, 0
        physical = []
        for block in variant["blocks"]:
            subtotal = Decimal(0)
            for row in block["rows"]:
                included = not block["excluded"] and not row["excluded"]
                if included or row["existing"]:
                    physical.append(row)
                charged = included and not row["existing"]
                row["price_conversion_note"] = estimate_liner.note(row)
                from . import estimate_plaster_catalog
                if row["kind"]=="plaster_component":row["price_conversion_note"]=estimate_plaster_catalog.note(row)
                if row["kind"]=="liner" and row.get("catalog_review_note"):
                    row["price_conversion_note"]=row["catalog_review_note"]+" "+row["price_conversion_note"]
                amount = (Decimal(row["quantity"]) * Decimal(row["price"])).quantize(CENT, rounding=ROUND_HALF_UP) if charged and row["price"] is not None and row["quantity"] is not None else None
                if charged and row['quantity'] is not None and estimate_liner.active(row):
                    amount = estimate_liner.amount(row)
                if charged and row['quantity'] is not None and construction.price_active(row):
                    amount = construction.amount(row)
                if charged and row["quantity"] is not None and estimate_plaster_catalog.active(row):
                    amount=estimate_plaster_catalog.amount(row)
                if result.get('visible_rounding'):
                    displayed_amount = rounding.amount(row)
                    if charged: amount = displayed_amount
                if charged and row.get('construction_unit_conflict'):
                    amount=None
                    if row['price'] is not None: missing+=1
                row["amount"] = _optional(amount)
                if charged and row["price"] is None:
                    missing += 1
                if charged and row["quantity"] is None:
                    missing_quantities += 1
                if charged and row["kind"] not in {"other", "work"} and not row["model"]:
                    models += 1
                if amount is not None:
                    subtotal += amount
            block["subtotal"] = str(subtotal.quantize(CENT))
            total += subtotal
        warnings = technology.warnings(result["inputs"]) + level_control.warnings(variant, result["inputs"]) + plaster_warnings.get(key, [])
        if result.get('construction_version'):
            warnings = [w for w in warnings if 'прочности/армирования' not in w]
            warnings.append(construction.CLIENT_NOTE)
            warnings.append('Вывоз: предполагается повторное использование пригодного грунта для засыпки, без разрыхления; подтвердите допущение и фактическое количество.')
            if any('ПРР: база неполная' in n for n in variant.get('construction_notes',[])):
                warnings.append('База ПРР неполная: масса и способ разгрузки части материалов уточняются.')
        if result['inputs'].get('designer_takeoff'):
            warnings.append('Геометрия чаши и количество закладных взяты из ведомости конструктора. Земляные работы и армирование уточняются отдельно.')
        elif result["inputs"].get("bowl_height"):
            warnings.append("Геометрия прямоугольной чаши с горизонтальным дном, без ступеней и лавок. Дополнительные строительные слои учитываются только при явном выборе технологии. Армирование и прочность требуют проекта.")
            if "concrete_total" not in result["geometry"]:
                warnings.append("Объём бетона не определён: укажите толщины стен и плиты.")
        else:
            warnings.append("Полная высота чаши не задана: отделка рассчитана только по глубине воды (историческая модель). Для полной чаши задайте высоту; строительные объёмы не подтверждены.")
        if any(r.get("quantity_stale") for r in physical):
            warnings.append("Размеры изменились: проверьте сохранённые ручные объёмы. Они не пересчитаны автоматически.")
        embedded_block = next(b for b in variant['blocks'] if b['id'] == 'embedded')
        if not embedded_block['excluded']:
            unresolved = [embedded.ROLES[r['embedded_role']] for r in embedded_block['rows'] if not r['excluded'] and not r['existing'] and r.get('embedded_role') and not r['model']]
            if unresolved:
                warnings.append('Закладные: не найдены подходящие товары для ' + embedded.PROFILES[variant['embedded_profile']] + ' и выбранной отделки: ' + ', '.join(unresolved) + '. Количества рассчитаны, цены требуют уточнения.')
            if not result['inputs'].get('designer_takeoff'):
                warnings.append('Количество закладных предварительное: по площади зеркала и расходу фильтрации. Проверьте пропускную способность конкретных моделей и размещение форсунок. Количество сливов — предварительная комплектация, не подтверждение безопасности всасывания.')
        variant['embedded_counts'] = embedded.counts(result['inputs'], result['geometry'], variant)
        for row in physical:
            origin = row.get("catalog")
            if not origin:
                continue
            label = row["name"]
            if row["kind"] in ACCESSORIES:
                row["selection_status"] = "preliminary_primary"
                row["selection_note"] = primary.proposal_note({**origin, "kind": row["kind"], "name": row["name"], "brand": row["brand"]}, result["inputs"])
                warnings.append(f"{label}: {row['selection_note']}")
                issue = primary.rejection({**origin, "kind": row["kind"], "name": row["name"], "brand": row["brand"]}, result["inputs"])
                if issue:
                    warnings.append(f"{label}: {issue} Сохранённая модель требует замены или ручного подтверждения.")
            if row.get('embedded_role'):
                if not embedded.matches({**origin, 'brand': row['brand']}, variant['embedded_profile'], result['inputs']['finish']):
                    warnings.append(f'{label}: материал, отделка или доступность не соответствуют выбранному комплекту закладных либо не подтверждены. Сохранена прежняя позиция; проверьте замену.')
            if origin["missing"]:
                warnings.append(f"{label}: товар исчез из выгрузки магазина; сохранённая цена требует подтверждения.")
            elif not origin["available"]:
                from .estimate_availability import reason as availability_reason
                warnings.append(f"{label}: {availability_reason(origin)}")
            if row["kind"] in {"pump", "heater"} and origin["heater_type"] != "exchanger":
                options = origin["power_options"] if row["kind"] == "heater" else ([origin["power"]] if origin["power"] != "unknown" else [])
                if result["inputs"]["power"] == "unknown" or not options:
                    warnings.append(f"{label}: подтвердите напряжение питания.")
                elif result["inputs"]["power"] not in options:
                    warnings.append(f"{label}: питание не соответствует выбранному для объекта.")
            if row["kind"] == "pump" and origin["nominal_flow"] and Decimal(origin["nominal_flow"]) < Decimal(result["geometry"]["required_flow"]):
                warnings.append(f"{label}: производительность из каталога ниже требуемого расхода.")
            if row["kind"] == "heater" and origin["heater_type"] not in heating_types(result["inputs"]):
                warnings.append(f"{label}: тип подогрева не соответствует параметрам бассейна.")
            if row["kind"] == "heater" and result["heating"]["power"] and origin["heating_power"] and Decimal(origin["heating_power"]) < Decimal(result["heating"]["power"]):
                warnings.append(f"{label}: мощность ниже заданной для подогрева.")
        if missing_quantities:
            warnings.append(f"Не указаны объёмы работ: {missing_quantities}. Заполните их по проекту; эти строки не включены в сумму.")
        if missing:
            warnings.append(f"Не указаны цены: {missing}. Показана только сумма заполненных строк.")
        if models:
            warnings.append(f"Не выбраны модели оборудования: {models}.")
        pumps, filters = ([r for r in physical if r["kind"] == kind] for kind in ("pump", "filter"))
        equipment_in_scope = any(not b["excluded"] and b["id"] == "equipment" for b in variant["blocks"])
        if equipment_in_scope and (not pumps or not filters):
            warnings.append("Для проверки фильтрации нужны насос и фильтр: добавьте их либо отметьте существующее оборудование.")
        if len(pumps) == len(filters) == 1 and all(Decimal(r["quantity"]) == 1 for r in pumps + filters):
            pump, filt = pumps[0]["specs"], filters[0]["specs"]
            head = result["inputs"]["required_head"]
            if not all((pump["flow"], pump["head"], filt["filter_flow"], head)) or Decimal(pump["head"] or 0) != Decimal(head or 0):
                warnings.append("Совместимость не подтверждена: укажите расход насоса при расчётном напоре и допустимый расход фильтра. Максимальный расход из названия модели не подходит.")
                nominal = (pumps[0].get("catalog") or {}).get("nominal_flow")
                if nominal and filt["filter_flow"] and Decimal(nominal) > Decimal(filt["filter_flow"]):
                    warnings.append("Предварительно по каталогу: производительность насоса выше допустимого расхода фильтра. Рассмотрите больший фильтр и подтвердите рабочую точку насоса.")
            else:
                if Decimal(pump["flow"]) > Decimal(filt["filter_flow"]):
                    warnings.append("Расход насоса выше допустимого для фильтра. Подберите больший фильтр либо пересчитайте режим насоса.")
                if Decimal(pump["flow"]) < Decimal(result["geometry"]["required_flow"]):
                    warnings.append("Расход насоса ниже требуемого для заданного времени оборота воды.")
            warnings.append("Обратную промывку, трубопроводы и рабочие режимы должен проверить инженер по кривым оборудования; эти проверки пока не автоматизированы.")
        elif pumps or filters:
            warnings.append("Несколько насосов/фильтров или неполный комплект: требуется расчёт гидравлической схемы.")
        if result["inputs"]["heating"] != "none":
            if equipment_in_scope and any(not any(r["kind"] == "heater" and r["model"] and row_heating_type(r, result["inputs"]) == source for r in physical) for source in heating_types(result["inputs"])):
                warnings.append("Нагреватель не подобран: в каталоге не найдена доступная модель с подтверждёнными мощностью, типом и питанием. Проверьте параметры либо выберите модель через каталог.")
            if result["heating"]["mode"] == "incomplete":
                warnings.append("Для подбора нагревателя задайте мощность либо температуры, время прогрева и запас.")
            elif result["heating"]["mode"] == "estimated":
                warnings.append("Мощность подогрева рассчитана предварительно по времени прогрева с заданным запасом. Теплопотери, особенно у открытого бассейна, рассчитываются отдельно; запас их не заменяет.")
            if "exchanger" in heating_types(result["inputs"]):
                if any(r["kind"] in ACCESSORIES and r.get("heating_unbound") and not r.get("heating_parent") for r in physical):
                    warnings.append("Связь насоса/клапана с теплообменником снята пользователем и автоматически не восстанавливается. Комплект первичного контура не подтверждён; выберите связь в редакторе строки. Автоматическое количество неизвестно, ручное сохранено.")
                if any(r["kind"] in ACCESSORIES and not r.get("heating_parent") for r in physical):
                    warnings.append("Есть непривязанные насосы/клапаны. Откройте строку кнопкой ✎, выберите «Теплообменник для этого насоса/клапана», сохраните и пересчитайте состав. Ручные количества сохранятся; новые пары добавятся только для отсутствующих связей.")
                for parent in (r for r in physical if r["kind"] == "heater" and row_heating_type(r, result["inputs"]) == "exchanger"):
                    if exchanger_count(parent) is None:
                        warnings.append("Для количества аксессуаров укажите целое число теплообменников в шт. или компл.; автоматический объём пока неизвестен.")
                        continue
                    for kind, name in ACCESSORIES.items():
                        accessories = [r for r in physical if r["kind"] == kind and r.get("heating_parent") == parent["id"]]
                        if sum((Decimal(r["quantity"] or 0) for r in accessories), Decimal(0)) != Decimal(parent["quantity"]):
                            warnings.append(f"{name}: количество не соответствует теплообменнику {parent['name']}. Пересчитайте состав или проверьте ручное количество/привязку.")
                if not result["inputs"].get("primary_pump_connection") or not result["inputs"].get("primary_valve_connection"):
                    warnings.append("Проверить: присоединения насоса и клапана на объекте не заданы; выбранные модели являются предварительными кандидатами. Размеры переходников не предполагаются.")
                warnings.append("Предварительная комплектация первичного контура НЕ подтверждает совместимость: нужны рабочая Q–H кривая, температура/давление/среда, Kv и минимальный перепад клапана. Qmax/Hmax не являются рабочей точкой; типовой насос 25/4 подходит не всем теплообменникам.")
                warnings.append("Первичный контур теплообменника: циркуляционный насос и электромагнитный клапан требуют подтверждения рабочей точки, температуры, давления, теплоносителя, питания и присоединений. Без этих данных автоматический подбор и цена не подтверждены.")
                warnings.append("Для теплообменника подтвердите мощность при фактической температуре и расходе теплоносителя, а также мощность котла.")
            if "heatpump" in heating_types(result["inputs"]):
                warnings.append("Для теплового насоса подтвердите тепловую мощность при расчётной температуре воздуха и воды; номинальная мощность может быть выше фактической.")
            if "electric" in heating_types(result["inputs"]):
                warnings.append("Для электронагревателя подтвердите выделенную электрическую мощность и минимальный расход воды.")
        if any(r["kind"] == "heater" for r in physical) and result["inputs"]["heating"] == "none":
            warnings.append("Выбран режим без подогрева, но нагреватель остался в составе. Исключите его, если он не нужен.")
        if result["inputs"]["finish"] and any(b["id"] == "finish" and not b["excluded"] for b in variant["blocks"]):
            warnings.append("Отделка: плёнка и геотекстиль с запасом 15%, работы без запаса; расчётные количества округляются вверх до целого м². Подготовка основания и расходники уточняются отдельно.")
        variant.update(total=str(total.quantize(CENT)), missing_prices=missing, missing_quantities=missing_quantities, missing_models=models, warnings=warnings, title=VARIANTS[key][0], preferred_brand={"economy": "Дешёвый подходящий", "standard": "Средний подходящий", "premium": "Дорогой подходящий"}[key])
        annotate(result, variant)
        from .estimate_candidates import annotate as annotate_candidates
        annotate_candidates(result, variant)
        from .estimate_auxiliary import annotate as annotate_auxiliary
        from .estimate_geotextile import annotate as annotate_geotextile
        annotate_auxiliary(result, variant, key)
        annotate_geotextile(result, variant)
        lighting.annotate(result, variant)
        temperature.annotate(variant)
        filter_media.annotate(result, variant)
        filter_gravel.annotate(result, variant)
        filter_valve.annotate(result, variant)
        uv.annotate(result, variant)
        if result.get('visible_rounding'):
            for block in variant['blocks']:
                for row in block['rows']:
                    rounding.notes(row)
    return result


def recalculate(raw, inputs):
    """Keep exclusions and manual edits; update only explicitly automatic quantities."""
    result = normalize_snapshot(raw)
    result["heating_accessories"] = 1
    result["level_system"] = 1
    old_inputs = result["inputs"].copy()
    old_finish = result["inputs"]["finish"]
    for variant in result["variants"].values():
        for block in variant["blocks"]:
            for row in block["rows"]:
                if row["kind"] == "heater":
                    row["heating_type"] = row_heating_type(row, result["inputs"])
    if old_inputs.get("designer_takeoff") and isinstance(inputs, dict):
        inputs = {**inputs, "designer_takeoff": old_inputs["designer_takeoff"]}
    result["inputs"] = normalize_inputs(delivery.defaults(inputs))
    result['visible_rounding'] = 1
    pvc.upgrade_rates(result)
    installation.initialize(result)
    corner.initialize(result)
    electrical.initialize(result)
    consumables.initialize(result)
    temperature.initialize(result)
    filter_media.initialize(result)
    filter_gravel.initialize(result)
    filter_valve.initialize(result)
    uv.initialize(result)
    delivery.initialize(result)
    if result.get("level_shared_inlet") and inputs.get("level_inlet_mode")=="automatic": result["level_shared_quantity_version"]=2
    # Upgrade only the editable copy; saved versions are never passed through here on load.
    works.add_works(result)
    works.fill_missing_prices(result)
    # Also adds geotextile when recalculating a legacy film estimate.
    change_finish(result, result["inputs"]["finish"], replace=old_finish != result["inputs"]["finish"])
    metrics = geometry(result["inputs"])
    technology_changed = any(old_inputs.get(k) != result["inputs"].get(k) for k in set(old_inputs) | set(result["inputs"]) if k.startswith("tech_"))
    dimensions_changed = any(old_inputs.get(k) != result["inputs"].get(k) for k in ("length", "width", "depth_start", "depth_end", "bowl_height", "wall_thickness", "slab_thickness"))
    for variant in result["variants"].values():
        for block in variant["blocks"]:
            for row in block["rows"]:
                if (dimensions_changed or technology_changed) and not row["auto_quantity"] and block["id"] in {"construction", "construction_materials", "finish"} and row["quantity"] is not None:
                    row["quantity_stale"] = True
                if row["basis"] == "concrete_total" and row["auto_quantity"] and "concrete_total" not in metrics:
                    # Removing dimensions must not leave apparently valid stale concrete volumes.
                    row["quantity_stale"] = True
                    row["quantity"] = None
                if row["kind"] in {"heater", *ACCESSORIES} and not row["existing"]:
                    active = (row_heating_type(row, result["inputs"]) in heating_types(result["inputs"])) if row["kind"] == "heater" else "exchanger" in heating_types(result["inputs"])
                    if not active and not row["excluded"]:
                        row.update(excluded=True, reason="Подогрев отключён")
                    elif active and row["excluded"] and row["reason"] == "Подогрев отключён":
                        row.update(excluded=False, reason="")
                if row['auto_quantity'] and row['basis'] in metrics and not row['existing']:
                    if row.get('finish_type') == 'film' and row['id'].startswith(('finish_material', 'finish_geotextile')):
                        row['basis'] = 'finish_stock'
                    elif row['id'].startswith(('finish_material', 'finish_work')):
                        row['basis'] = 'finish_net'
                    if row.get('finish_type') == 'film' and row['id'].startswith('finish_material') and 'liner_cut_area' in metrics:
                        row['basis'] = 'liner_cut_area'
                    row['quantity'] = metrics[row['basis']] if row['basis'] in designer.LINER_BASES else embedded.ceil_quantity(metrics[row['basis']])
    ensure_heating_rows(result)
    lighting.sync(result, create=True)
    update_construction_quantities(result)
    # Capture deletions before technology can synthesize its legacy volume placeholder.
    initialized_plaster = plaster_systems.initialized_tiers(result)
    deleted_plaster = {tier for tier in initialized_plaster
        if not any(r['id'] == 'tech_plaster_material'
                   for b in result['variants'][tier]['blocks'] for r in b['rows'])}
    metrics.update(technology.apply(result, create=True))
    for tier in deleted_plaster:
        for block in result['variants'][tier]['blocks']:
            block['rows'] = [r for r in block['rows'] if r['id'] != 'tech_plaster_material']
    plaster_systems.apply(result, create=True)
    result['geometry'] = metrics
    embedded.ensure_rows(result)
    embedded.update_quantities(result)
    level_control.sync(result, create=True)
    finishing_work.initialize(result)
    return evaluate(result)
