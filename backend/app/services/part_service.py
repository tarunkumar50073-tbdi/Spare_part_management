"""Part master business logic."""
import io
from decimal import Decimal, InvalidOperation

from flask import g, has_request_context

from app.extensions import db
from app.models.part import Part, CATEGORIES
from app.repositories.part_repository import PartRepository
from app.repositories.supplier_repository import SupplierRepository
from app.services.audit_log_service import AuditLogService
from app.services.live_stock_service import LiveStockService
from app.utils.db_tx import atomic
from app.utils.rate_list import all_rates, has_rate, list_rate
from app.utils.exceptions import NotFoundError, ConflictError
from app.utils.excel_io import (bulk_import, build_template, build_export, normalize_header, sheets_from_upload,
                                to_number, to_text)

# Normalized (upper, no space/dash/slash) input -> canonical CATEGORIES value,
# so an Excel cell like "Maintenance / Tool Room" or "in parts" still matches.
CATEGORY_ALIASES = {c.upper().replace(" ", "").replace("-", "").replace("/", ""): c for c in CATEGORIES}

FIELD_ALIASES = {
    "part_no": {"partno", "partnumber", "itemcode"},
    # Item Description (13 Nov 2026; "Part Name" / "Description" in older files).
    "part_name": ("itemdescription", "partname", "description"),
    "uom": {"uom", "unit", "unitofmeasure"},
    "barcode": ("qrcode", "barcode", "scancode"),   # "QR Code" since 13 Nov 2026
    "part_type": {"parttype", "routing", "materialrouting"},
    "min_stock_level": {"minstocklevel", "minstock", "min"},
    "reorder_level": {"reorder", "reorderlevel", "reorderpoint", "reorderqty", "reoder", "reoderlevel"},
    "max_stock_level": {"maxstocklevel", "maxstock", "max"},
    "category": {"category"},
    "sub_category": {"subcategory"},
    # Model No. (13 Nov 2026, "specification ki jagah model no"). An older file
    # headed "Specification" - or one with both "Specification" and the old,
    # always-empty "Model No" column - is read by its Specification column.
    "specification": ("specification", "spec", "specs", "specdetails",
                      "modelno", "modelnumber", "partmodelno", "partmodel", "model"),
    "discontinued": {"discontinued", "notrequired", "discontinue"},
    "new_part_no": {"newpartno", "newpartnumber"},
    "old_part_no": {"oldpartno", "oldpartnumber", "referencecode"},
    # The Spare store calls it Pkt Qty (13 Nov 2026): the qty each of our QR
    # packets of the part holds; only a part with one is packed.
    "package_standard": {"packagestandard", "packgstnd", "packingstandard",
                         "pktqty", "pktqyt", "packetqty", "pkt", "packqty", "qtyperpacket", "packetquantity"},
    "supplier_code": {"suppliercode", "vendorcode"},
    "daily_consumption": {"dailyconsumption", "consumption", "dailyconsumptionqty"},
    "unit_price": {"unitprice", "rate", "price"},
    # The two fields the Spare Parts Store is organised around — its dashboard
    # groups by the rack parsed out of location and flags rework parts by
    # rework_location. Neither had a way in before, so the only way to set them
    # was the one-off loader script.
    "location": {"location", "storelocation", "binlocation", "shelf"},
    "rework_location": {"reworklocation", "reworkloc", "reworkshelf", "reworkitemlocation"},
    # The section's name within the part's store (the DX sheet's Section column).
    "section": {"section", "sectionname"},
}
REQUIRED_FIELDS = ["part_no", "part_name"]


def _aliases_for(data):
    """The column names to read the file by. A file with "Sub Category" (the
    Child Part layout and every older file) reads Category as the broad group,
    as it always did. A file without one — the Spare Parts Store's DX sheet
    layout — has Category = the part's kind (sub_category) and no broad column;
    a file from the short-lived "Main Category" template reads that heading as
    the broad group. `data` is rewound for the import."""
    heads = set()
    try:
        for _, make_rows in sheets_from_upload(data):
            for i, row in enumerate(make_rows()):
                if i >= 15:
                    break
                heads |= {normalize_header(c) for c in (row or ()) if c is not None}
    except ValueError:
        pass
    finally:
        data.seek(0)
    if any(h.startswith("subcategory") for h in heads):
        return FIELD_ALIASES
    if any(h.startswith("maincategory") for h in heads):
        return {**FIELD_ALIASES, "category": ("maincategory",), "sub_category": ("category",)}
    if "category" in heads:
        return {**FIELD_ALIASES, "category": (), "sub_category": ("category",)}
    return FIELD_ALIASES

TEMPLATE_COLUMNS = [
    "Part No", "Item Description", "UOM", "QR Code", "Part Type (DOL/OTHER)", "Min Stock Level", "Reorder Level", "Max Stock Level",
    "Category (BOP/Import/Maintenance-Tool Room/Consumable/In-Parts)", "Sub Category", "Model No", "New Part No", "Old Part No", "Package Standard",
    "Supplier Code", "Daily Consumption", "Unit Price", "Location", "Rework Location",
]

EXPORT_COLUMNS = [
    ("Part No", "part_no"), ("Item Description", "part_name"), ("UOM", "uom"), ("QR Code", "barcode"),
    ("Part Type", "part_type"), ("Min Stock Level", "min_stock_level"),
    ("Reorder Level", "reorder_level"), ("Max Stock Level", "max_stock_level"), ("Status", "status_label"),
    ("Category", "category"), ("Sub Category", "sub_category"), ("Model No", "specification"),
    ("New Part No", "new_part_no"), ("Old Part No", "old_part_no"), ("Package Standard", "package_standard"),
    ("Supplier Code", "supplier_code"), ("Daily Consumption", "daily_consumption"), ("Unit Price", "unit_price"),
    ("Location", "location"), ("Rework Location", "rework_location"), ("Store", "store_code"),
    ("Discontinued", "discontinued_label"),
]

# The Spare Parts Store's Part Master file in its DX sheet's order (27 Oct 2026:
# "part master ki file excel k according sahi kar k bna"): each part shown by
# its Section, Category = the part's kind. No broad category (every spare is
# Maintenance/Tool Room) and no Part Type (an internal routing field). Supplier
# and Status are for reading — the import does not take them.
SPARE_STORE = "MAINTENANCE"
SPARE_CATEGORY = "Maintenance/Tool Room"
SPARE_EXPORT_COLUMNS = [
    ("Part No", "part_no"), ("Location", "location"), ("Rework Location", "rework_location"),
    ("Section", "section"), ("Category", "sub_category"), ("Model No", "specification"),
    ("Pkt Qty", "package_standard"), ("Item Description", "part_name"), ("UOM", "uom"), ("Supplier", "supplier"),
    ("Min", "min_stock_level"), ("Max", "max_stock_level"), ("Reorder Level", "reorder_level"),
    ("Rate", "unit_price"), ("QR Code", "barcode"),
    ("Discontinued", "discontinued_label"), ("Status", "status_label"),
]
SPARE_TEMPLATE_COLUMNS = [label for label, key in SPARE_EXPORT_COLUMNS if key not in ("supplier", "status_label")]


def _parts_by_no():
    """Every part by its lower-cased Part No, read once per import or preview.

    Both used to look each row up on its own (a query per row, plus an
    autoflush before it). With the database across the network that was
    hundreds of round trips: on 10 Nov 2026 a 743-row file over Tailscale took
    minutes and the preview came back as an error. Part No matching stays
    case-insensitive and trimmed, as PartRepository.get_by_part_no does."""
    return {(p.part_no or "").strip().lower(): p for p in Part.query.all()}


def _section_ids():
    """(store code, SECTION NAME) -> section id, for the active sections."""
    from app.models.store import Section, Store
    rows = (db.session.query(Section.id, Store.code, Section.name)
            .join(Store, Store.id == Section.store_id).filter(Section.is_active.is_(True)))
    return {(code, (name or "").strip().upper()): sid for sid, code, name in rows}


def _actor():
    """(name for the remark, AuditLog.user). The user column only allows
    SYSTEM/STORE, so the person's name goes in the remark: a signed-in person
    is a STORE action, the ERP key or a script is SYSTEM."""
    if has_request_context():
        user = getattr(g, "current_user", None)
        if user is not None:
            return user.username, "STORE"
        if getattr(g, "is_machine", False):
            return "ERP", "SYSTEM"
    return "system", "SYSTEM"


def _yes_no(v):
    """An Excel Yes / No cell as True / False; blank or anything else = None."""
    text = str(v or "").strip().lower()
    return True if text in ("yes", "y", "1", "true") else False if text in ("no", "n", "0", "false") else None


def _blank(v):
    return v is None or (isinstance(v, str) and not v.strip())


def _as_decimal(v):
    if isinstance(v, bool) or not isinstance(v, (int, float, Decimal)):
        return None
    try:
        return Decimal(str(v))
    except InvalidOperation:
        return None


def _same(old, new):
    # 5.00 stored vs 5 sent is no change, nor is blank vs None.
    if _blank(old) and _blank(new):
        return True
    a, b = _as_decimal(old), _as_decimal(new)
    if a is not None and b is not None:
        return a == b
    return old == new


def _fmt(v):
    if _blank(v):
        return "blank"
    if isinstance(v, bool):
        return "yes" if v else "no"
    d = _as_decimal(v)
    if d is not None:
        return format(d.normalize(), "f")
    s = str(v).strip()
    return s if len(s) <= 60 else s[:57] + "..."


def _changes(part, data):
    """'field old -> new' for each field this write actually changes."""
    return [
        f"{key} {_fmt(getattr(part, key))} -> {_fmt(new)}"
        for key, new in data.items()
        if hasattr(part, key) and not _same(getattr(part, key), new)
    ]


class PartService:
    def __init__(self):
        self.repo = PartRepository()
        self.supplier_repo = SupplierRepository()
        self.audit = AuditLogService()

    def _audit(self, action, entity_id, subject, detail):
        name, user = _actor()
        self.audit.log(action=action, entity_type="PART", entity_id=entity_id, user=user,
                       remarks=f"{subject} by {name}: {detail}"[:255])

    def list_parts(self, keyword=None, is_active=None, store_code=None, section_id=None, missing=None,
                   category=None, sub_category=None, rack=None):
        return self.repo.search(
            keyword=keyword, is_active=is_active,
            store_code=store_code, section_id=section_id, missing=missing,
            category=category, sub_category=sub_category, rack=rack,
        )

    def count_missing(self, store_code=None, is_active=None):
        return self.repo.count_missing(store_code=store_code, is_active=is_active)

    def derive_component_types(self, store_code, only_missing=True, dry_run=False):
        """Auto-fill each spare's sub_category (component type: Sensor / Cylinder
        / Pilot Pin / Punch …) from its description. `only_missing` leaves parts
        that already carry a sub_category alone; `dry_run` previews the counts
        without writing. Reports the distribution + a sample of the parts nothing
        matched (pure catalog codes a human still has to look at)."""
        from collections import Counter
        from app.utils.db_tx import atomic
        from app.utils.part_category import derive_component_type

        parts = self.repo.get_active(store_code)
        dist = Counter()
        to_set = []
        uncategorised = []
        for p in parts:
            if only_missing and (p.sub_category or "").strip():
                dist["(already set)"] += 1
                continue
            component = derive_component_type(p.part_name)
            if component is None:
                dist["(uncategorised)"] += 1
                if len(uncategorised) < 15:
                    uncategorised.append(p.part_no)
                continue
            dist[component] += 1
            if p.sub_category != component:
                to_set.append((p, component))

        if not dry_run and to_set:
            with atomic():
                for p, component in to_set:
                    self.repo.update(p, sub_category=component)

        matched = sum(v for k, v in dist.items() if not k.startswith("("))
        return {
            "store_code": store_code,
            "dry_run": dry_run,
            "total_parts": len(parts),
            "matched": matched,
            "updated": 0 if dry_run else len(to_set),
            "would_update": len(to_set) if dry_run else None,
            "distribution": dict(dist.most_common()),
            "uncategorised_sample": uncategorised,
        }

    def get(self, part_id):
        part = self.repo.get_by_id(part_id)
        if not part:
            raise NotFoundError(f"Part {part_id} not found")
        return part

    def create(self, data):
        if self.repo.get_by_part_no(data["part_no"]):
            raise ConflictError(f"Part no {data['part_no']} already exists")
        if data.get("store_code") == SPARE_STORE and not data.get("category"):
            data = {**data, "category": SPARE_CATEGORY}   # every spare's broad group
        if not has_rate(data.get("unit_price")) and list_rate(data["part_no"]) is not None:
            data = {**data, "unit_price": list_rate(data["part_no"])}   # store Rate List
        # The part and its audit row commit together, or neither does.
        with atomic():
            part = self.repo.create(**data)
            self._audit("PART_CREATED", part.id, part.part_no, f"created ({part.part_name})")
        LiveStockService.invalidate_rows_cache()
        return part

    def update(self, part_id, data):
        part = self.get(part_id)
        # Read before the write; an update that changes nothing logs nothing.
        changes = _changes(part, data)
        with atomic():
            updated = self.repo.update(part, **data)
            if changes:
                self._audit("PART_UPDATED", part.id, part.part_no, "; ".join(changes))
        # cov_days / rack columns in the cached Live Stock rows depend on
        # Part fields (daily_consumption, category, etc.) — drop the cache so
        # they don't read stale for the TTL after an edit (audit finding M-3).
        LiveStockService.invalidate_rows_cache()
        return updated

    def delete(self, part_id):
        part = self.get(part_id)
        photos = part.photo_files
        with atomic():
            self._audit("PART_DELETED", part.id, part.part_no, f"deleted ({part.part_name})")
            self.repo.delete(part)
        LiveStockService.invalidate_rows_cache()
        if photos:
            from app.services.part_image_service import PartImageService
            PartImageService.forget(*photos)

    def bulk_import_excel(self, file_stream, store_code=None, section_id=None,
                          user=None, filename=None, sheet_name=None):
        """Upsert by Part No — creates new parts, updates fields on existing
        ones (e.g. bulk-setting daily_consumption/category for an already-
        loaded part master), rather than rejecting duplicates outright.

        store_code/section_id stamp NEW rows with the store the file was
        uploaded from, so a spares list imported from inside the Spare Parts
        Store does not land with store_code = NULL and vanish from every
        dashboard. An existing part keeps the store it already has — an import
        is for filling fields in, not for moving parts between stores.

        Reports a granular outcome (inserted / updated / failed) and records the
        run in the import history. Missing parts are never auto-deleted.
        """
        stats = {"inserted": 0, "updated": 0}
        section_ids = _section_ids()
        parts = _parts_by_no()
        suppliers = {}
        rate_list = all_rates()   # read once, not per new row

        def row_processor(raw_row):
            part_no = to_text(raw_row.get("part_no"))
            if not part_no:
                raise ValueError("Part No is required")

            existing = parts.get(part_no.strip().lower())
            category_raw = to_text(raw_row.get("category"), "").upper().replace(" ", "").replace("-", "").replace("/", "")
            category = CATEGORY_ALIASES.get(category_raw)
            supplier_code = to_text(raw_row.get("supplier_code"))
            if supplier_code and supplier_code not in suppliers:
                suppliers[supplier_code] = self.supplier_repo.get_by_vendor_code(supplier_code)
            supplier = suppliers.get(supplier_code) if supplier_code else None

            # min/max belong in here, not only on the Part(...) below. They
            # were update-only-for-new-rows, so the intended way to fill the
            # spares store's 298 missing maximums — export, type the Max
            # column, re-import — reported "N rows imported" and changed
            # nothing at all. Every other field on this dict was already
            # updatable; these two were simply left out.
            fields = {
                # Blank (or no UOM column at all) leaves an existing part's
                # UOM alone like every other field here; it used to reset it
                # to PCS, so a rates-only file would have turned every KG / MTR
                # / LTR part into PCS. A new part still gets PCS below.
                "uom": to_text(raw_row.get("uom"), "") or None,
                "barcode": to_text(raw_row.get("barcode"), "") or None,
                "min_stock_level": to_number(raw_row.get("min_stock_level"), None),
                "reorder_level": to_number(raw_row.get("reorder_level"), None),
                "max_stock_level": to_number(raw_row.get("max_stock_level"), None),
                "category": category,
                "sub_category": to_text(raw_row.get("sub_category"), "") or None,
                "specification": to_text(raw_row.get("specification"), "") or None,
                "new_part_no": to_text(raw_row.get("new_part_no"), "") or None,
                "old_part_no": to_text(raw_row.get("old_part_no"), "") or None,
                # Pkt Qty: 0 takes the part off the packed list (a blank cell
                # leaves it, as every field), so 0 is kept and cleared below.
                "package_standard": to_number(raw_row.get("package_standard"), None),
                "supplier_id": supplier.id if supplier else None,
                "daily_consumption": to_number(raw_row.get("daily_consumption"), None),
                "unit_price": to_number(raw_row.get("unit_price"), None),
                "location": to_text(raw_row.get("location"), "") or None,
                "rework_location": to_text(raw_row.get("rework_location"), "") or None,
                # Yes / No; blank leaves it as it is (the importer's rule).
                "discontinued": _yes_no(raw_row.get("discontinued")),
            }
            section_name = to_text(raw_row.get("section"), "")
            if section_name:
                part_store = existing.store_code if existing else store_code
                sid = section_ids.get((part_store, section_name.upper()))
                if sid is None:
                    raise ValueError(f"{part_no}: Section '{section_name}' is not a section of this store")
                fields["section_id"] = sid

            if existing:
                # A blank cell leaves the field alone rather than clearing it.
                # That is this importer's rule for every other field, and the
                # safer half of the choice: someone exporting 485 rows to fix
                # forty maximums must not silently wipe the other 445 by
                # leaving their columns untouched. Clearing a value stays a
                # deliberate act — do it on the screen, not by omission.
                for key, value in fields.items():
                    if value is not None:
                        setattr(existing, key, value)
                if fields.get("package_standard") is not None and float(fields["package_standard"]) <= 0:
                    existing.package_standard = None
                stats["updated"] += 1
                return

            part_name = to_text(raw_row.get("part_name"))
            if not part_name:
                raise ValueError("Item Description is required")
            part_type = to_text(raw_row.get("part_type"), "OTHER").upper()
            if part_type not in ("DOL", "OTHER", "TOOL_ROOM"):
                part_type = "OTHER"

            new_fields = dict(fields)
            if new_fields.get("package_standard") is not None and float(new_fields["package_standard"]) <= 0:
                new_fields["package_standard"] = None
            # min_stock_level is NOT NULL on the model, so a new row with a
            # blank Min column needs the column default rather than None.
            if new_fields["min_stock_level"] is None:
                new_fields["min_stock_level"] = 0
            if new_fields["uom"] is None:
                new_fields["uom"] = "PCS"
            if not has_rate(new_fields.get("unit_price")) and list_rate(part_no, rate_list) is not None:
                new_fields["unit_price"] = list_rate(part_no, rate_list)   # store Rate List
            if new_fields["category"] is None and store_code == SPARE_STORE:
                new_fields["category"] = SPARE_CATEGORY
            # The row's own Section wins over the one the upload was made from.
            row_section = new_fields.pop("section_id", None)

            part = Part(
                part_no=part_no,
                part_name=part_name,
                part_type=part_type,
                store_code=store_code,
                section_id=row_section or section_id,
                **new_fields,
            )
            db.session.add(part)
            # The same Part No further down the file updates this new part,
            # as the per-row lookup (after its autoflush) used to.
            parts[part_no.strip().lower()] = part
            stats["inserted"] += 1

        data = io.BytesIO(file_stream.read())
        report = bulk_import(data, _aliases_for(data), REQUIRED_FIELDS, row_processor, sheet_name)
        LiveStockService.invalidate_rows_cache()
        report["inserted"] = stats["inserted"]
        report["updated"] = stats["updated"]
        report["failed"] = report.get("error_count", 0)
        report["skipped"] = 0
        # Record the run (a temporary-master audit trail until ERP is the source).
        from app.models.part_import_history import PartImportHistory
        hist = PartImportHistory(
            filename=filename, store_code=store_code, imported_by=user,
            total_rows=report.get("total_rows", 0),
            inserted=stats["inserted"], updated=stats["updated"],
            failed=report.get("error_count", 0),
        )
        db.session.add(hist)
        db.session.commit()
        report["history_id"] = hist.id
        # One summary row per run — the per-row detail lives in the import history.
        if stats["inserted"] or stats["updated"]:
            name, audit_user = _actor()
            self.audit.log(
                action="PARTS_IMPORTED", entity_type="PART", entity_id=None, user=audit_user,
                remarks=(f"Import #{hist.id} ({filename or 'file'}) by {user or name}: "
                         f"{stats['inserted']} added, {stats['updated']} updated, "
                         f"{report.get('error_count', 0)} failed of {report.get('total_rows', 0)}")[:255],
            )
        return report

    def preview_import(self, file_stream, sheet_name=None, store_code=None):
        """Dry-run: parse + validate the file and return the planned action for
        every row (INSERT / UPDATE / ERROR) WITHOUT writing anything. Detects
        duplicate Part No. within the same file, and a Section that is not one
        of the part's store. Lets the user confirm before committing (spec §2)."""
        from app.utils.excel_io import read_rows, AmbiguousSheetError
        from app.utils.exceptions import BadRequestError
        try:
            data = io.BytesIO(file_stream.read())
            rows = list(read_rows(data, _aliases_for(data), REQUIRED_FIELDS, sheet_name))
        except AmbiguousSheetError as exc:
            raise BadRequestError(str(exc), errors={"sheets": exc.sheet_names}) from exc
        except ValueError as exc:
            raise BadRequestError(str(exc)) from exc

        counts = {"insert": 0, "update": 0, "error": 0}
        preview = []
        seen = {}
        section_ids = _section_ids()
        parts = _parts_by_no()
        for row_no, raw in rows:
            part_no = to_text(raw.get("part_no"))
            part_name = to_text(raw.get("part_name"))
            section_name = to_text(raw.get("section"), "")
            action, reason = "INSERT", None
            existing = parts.get(part_no.strip().lower()) if part_no else None
            part_store = existing.store_code if existing else store_code
            if not part_no:
                action, reason = "ERROR", "Part No is required"
            elif part_no in seen:
                action, reason = "ERROR", f"Duplicate Part No in file (first at row {seen[part_no]})"
            elif section_name and part_store and (part_store, section_name.upper()) not in section_ids:
                action, reason = "ERROR", f"Section '{section_name}' is not a section of this store"
            elif existing:
                action = "UPDATE"
            elif not part_name:
                action, reason = "ERROR", "Part Name is required for a new part"
            if part_no and part_no not in seen:
                seen[part_no] = row_no
            counts[action.lower()] += 1
            preview.append({"row": row_no, "part_no": part_no, "part_name": part_name,
                            "action": action, "reason": reason})
        return {"total_rows": len(rows), "counts": counts, "rows": preview}

    def import_history(self, limit=50):
        from app.models.part_import_history import PartImportHistory
        q = PartImportHistory.query.order_by(
            PartImportHistory.created_at.desc(), PartImportHistory.id.desc())
        if limit:
            q = q.limit(limit)
        return [{
            "id": h.id, "filename": h.filename, "store_code": h.store_code,
            "total_rows": h.total_rows, "inserted": h.inserted, "updated": h.updated,
            "failed": h.failed, "imported_by": h.imported_by,
            "at": h.created_at.isoformat() if h.created_at else None,
        } for h in q.all()]

    @staticmethod
    def build_template(store_code=None):
        return build_template(SPARE_TEMPLATE_COLUMNS if store_code == SPARE_STORE else TEMPLATE_COLUMNS)

    def export_all(self, store_code=None):
        """The whole master, or one store's slice of it. Scoped because the
        export is the input to the import: a Spare Parts keeper filling in
        maximums should get 485 rows to work through, not 739 with the child
        parts mixed in. The Spare Parts Store's file is in its DX sheet's
        layout, section by section."""
        query = self.repo.get_all()
        if store_code:
            query = query.filter(Part.store_code == store_code)
        spare = store_code == SPARE_STORE
        gate = {}
        if spare:
            from app.services.spare_stock_service import SpareStockService
            gate = SpareStockService().part_facts(store_code)
        rows = []
        parts = query.order_by(Part.part_no.asc()).all()
        if spare:
            parts.sort(key=lambda p: ((p.section.name if p.section else "~").upper(), p.part_no))
        for part in parts:
            rows.append({
                "section": part.section.name if part.section else "",
                "supplier": (part.supplier.supplier_name if part.supplier
                             else gate.get(str(part.id), {}).get("supplier", "")),
                "part_no": part.part_no, "part_name": part.part_name, "uom": part.uom,
                "barcode": part.barcode or "",
                "part_type": part.part_type,
                "min_stock_level": float(part.min_stock_level or 0),
                "reorder_level": float(part.reorder_level) if part.reorder_level is not None else "",
                "max_stock_level": float(part.max_stock_level) if part.max_stock_level is not None else "",
                "status_label": "Active" if part.is_active else "Inactive",
                "category": part.category or "", "sub_category": part.sub_category or "",
                "specification": part.specification or "",
                "new_part_no": part.new_part_no or "", "old_part_no": part.old_part_no or "",
                "package_standard": float(part.package_standard) if part.package_standard is not None else "",
                "supplier_code": part.supplier.vendor_code if part.supplier else "",
                "daily_consumption": float(part.daily_consumption) if part.daily_consumption is not None else "",
                "unit_price": float(part.unit_price) if part.unit_price is not None else "",
                "location": part.location or "",
                "rework_location": part.rework_location or "",
                "store_code": part.store_code or "",
                "discontinued_label": "Yes" if part.discontinued else "",
            })
        return build_export(SPARE_EXPORT_COLUMNS if spare else EXPORT_COLUMNS, rows)
