"""Excel-export van de rittenregistratie (een tabblad per auto + overzicht + controle)."""
import json
import re
from datetime import date, datetime

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

HEADER_FILL = PatternFill("solid", fgColor="1F3A5F")
HEADER_FONT = Font(bold=True, color="FFFFFF")
BOLD = Font(bold=True)
TITLE = Font(bold=True, size=14)
THIN = Side(style="thin", color="BFBFBF")
BOX = Border(top=THIN, bottom=THIN, left=THIN, right=THIN)
KM = "#,##0"
DATE = "DD-MM-YYYY"


def _clean(value):
    """Verwijder stuurtekens; Excel-bestanden mogen die niet bevatten."""
    if isinstance(value, str):
        return ILLEGAL_CHARACTERS_RE.sub("", value)
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    return value


def _rows(rows):
    return [_clean({k: row[k] for k in row.keys()}) for row in rows]


def _formulas_to_text(wb):
    """De app schrijft zelf geen formules: alles wat met '=' begint is invoer en moet tekst blijven."""
    for ws in wb:
        for row in ws.iter_rows():
            for c in row:
                if c.data_type in ("f", "e"):
                    c.data_type = "s"
                    c.quotePrefix = True


def d(value):
    return date.fromisoformat(value) if value else None


def _header(ws, row, labels, widths=None):
    for i, label in enumerate(labels, 1):
        c = ws.cell(row=row, column=i, value=label)
        c.fill, c.font, c.border = HEADER_FILL, HEADER_FONT, BOX
        c.alignment = Alignment(wrap_text=True, vertical="center")
    if widths:
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w


def _sheet_name(base, used):
    name = re.sub(r"[\[\]:*?/\\']", "-", base or "")[:28] or "Auto"
    n, out = 2, name
    while out in used:
        out = f"{name[:25]}-{n}"
        n += 1
    used.add(out)
    return out


def build_workbook(user, year, vehicles, trips, history, kinds):
    user, vehicles, trips = _rows([user])[0], _rows(vehicles), _rows(trips)
    wb = Workbook()
    ov = wb.active
    ov.title = "Overzicht"
    y0, y1 = date(year, 1, 1), date(year, 12, 31)

    ov["A1"] = f"Rittenregistratie {year}"
    ov["A1"].font = TITLE
    ov["A2"], ov["B2"] = "Naam", user["name"]
    ov["A3"], ov["B3"] = "Gemaakt op", datetime.now().strftime("%d-%m-%Y %H:%M")
    for r in (2, 3):
        ov.cell(row=r, column=1).font = BOLD

    cols = ["Kenteken", "Merk", "Type", "Rol", "Ter beschikking van", "Ter beschikking tot", "Ritten",
            "Zakelijk km", "Woon-werk km", "Privé km", "Privé-omrij km", "Privé totaal km", "Totaal km"]
    _header(ov, 5, cols, [12, 14, 18, 22, 14, 14, 8, 12, 12, 10, 12, 13, 11])

    used = {"Overzicht", "Controle", "Wijzigingen"}
    by_vehicle = {}
    for t in trips:
        by_vehicle.setdefault(t["vehicle_id"], []).append(t)

    row = 6
    grand = [0] * 6
    gaps = []
    for v in vehicles:
        vt = by_vehicle.get(v["id"], [])
        period_from = max(d(v["start_date"]), y0)
        period_to = min(d(v["end_date"]), y1) if v["end_date"] else y1
        sums = {k: 0 for k in kinds}
        detour = 0
        for t in vt:
            sums[t["kind"]] += t["end_km"] - t["start_km"]
            detour += t["detour_km"]
        private = sums["prive"] + detour
        total = sum(sums.values())
        role = "Hoofdgebruiker" if v["is_owner"] else f"Bestuurder (auto van {v['owner_name']})"
        values = [v["kenteken"], v["merk"], v["type"], role, period_from, period_to, len(vt),
                  sums["zakelijk"], sums["woonwerk"], sums["prive"], detour, private, total]
        for i, val in enumerate(values, 1):
            c = ov.cell(row=row, column=i, value=val)
            c.border = BOX
            if i in (5, 6):
                c.number_format = DATE
            elif i >= 7:
                c.number_format = KM
        for i, val in enumerate([len(vt), sums["zakelijk"], sums["woonwerk"], sums["prive"], detour, private]):
            grand[i] += val
        row += 1

        # --- tabblad per auto
        ws = wb.create_sheet(_sheet_name(v["kenteken"], used))
        ws["A1"] = f"Rittenregistratie {year} - {v['kenteken']}"
        ws["A1"].font = TITLE
        info = [("Naam", user["name"]), ("Merk", v["merk"]), ("Type", v["type"]), ("Kenteken", v["kenteken"]),
                ("Ter beschikking gesteld van", d(v["start_date"])),
                ("Ter beschikking gesteld tot", d(v["end_date"]) if v["end_date"] else "heden"),
                ("Hoofdgebruiker", v["owner_name"]),
                ("Extra bestuurders", v["drivers"] or "geen")]
        if not v["is_owner"]:
            info.append(("Let op", f"Alleen ritten van {user['name']}; volledige registratie bij {v['owner_name']}."))
        for i, (k, val) in enumerate(info, 2):
            ws.cell(row=i, column=1, value=k).font = BOLD
            c = ws.cell(row=i, column=3, value=val)
            if isinstance(val, date):
                c.number_format = DATE
                c.alignment = Alignment(horizontal="left")
        start = len(info) + 3
        _header(ws, start, ["Datum", "Beginstand", "Eindstand", "Afstand km", "Vertrekadres", "Aankomstadres",
                            "Soort rit", "Afwijkende route", "Privé-omrij km", "Toelichting", "Bestuurder"],
                [12, 12, 12, 11, 34, 34, 11, 28, 13, 30, 18])
        ws.freeze_panes = ws.cell(row=start + 1, column=1)
        r = start + 1
        prev = None
        for t in vt:
            vals = [d(t["date"]), t["start_km"], t["end_km"], t["end_km"] - t["start_km"], t["from_addr"],
                    t["to_addr"], kinds[t["kind"]], t["route"] or "", t["detour_km"] or 0, t["note"] or "", t["driver_name"]]
            for i, val in enumerate(vals, 1):
                c = ws.cell(row=r, column=i, value=val)
                c.border = BOX
                c.alignment = Alignment(vertical="top", wrap_text=i in (5, 6, 8, 10))
                if i == 1:
                    c.number_format = DATE
                elif i in (2, 3, 4, 9):
                    c.number_format = KM
            if v["is_owner"] and prev and t["start_km"] != prev["end_km"]:
                gaps.append((v["kenteken"], prev, t))
            prev = t
            r += 1
        r += 1
        for label, val in [("Zakelijk", sums["zakelijk"]), ("Woon-werk", sums["woonwerk"]),
                           ("Privé", sums["prive"]), ("Privé-omrijkilometers", detour),
                           ("Privé totaal", private), ("Totaal", total)]:
            ws.cell(row=r, column=3, value=label).font = BOLD
            c = ws.cell(row=r, column=4, value=val)
            c.number_format, c.font = KM, BOLD
            r += 1
        ws.print_title_rows = f"{start}:{start}"
        ws.page_setup.orientation = "landscape"
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True

    ov.cell(row=row, column=1, value="Totaal").font = BOLD
    for i, val in enumerate(grand, 7):
        c = ov.cell(row=row, column=i, value=val)
        c.number_format, c.font, c.border = KM, BOLD, BOX
    c = ov.cell(row=row, column=13, value=grand[1] + grand[2] + grand[3])
    c.number_format, c.font, c.border = KM, BOLD, BOX

    row += 2
    ov.cell(row=row, column=1, value="Privé kilometers dit jaar").font = BOLD
    c = ov.cell(row=row, column=6, value=grand[5])
    c.number_format, c.font = KM, BOLD
    row += 1
    ov.cell(row=row, column=1, value=("Onder de grens van 500 km privé." if grand[5] <= 500
                                      else "LET OP: meer dan 500 km privé."))
    row += 1
    ov.cell(row=row, column=1, value="Woon-werkritten tellen fiscaal als zakelijk. Privé totaal = privéritten "
                                     "+ privé-omrijkilometers tijdens zakelijke ritten.").font = Font(italic=True,
                                                                                                    color="666666")
    row += 1
    ov.cell(row=row, column=1, value="Bij auto's waarvan je hoofdgebruiker bent tellen ook de ritten van extra "
                                     "bestuurders mee (kolom Bestuurder per tabblad).").font = Font(italic=True,
                                                                                                color="666666")

    # --- controle
    ctl = wb.create_sheet("Controle")
    ctl["A1"] = "Controle aansluiting kilometerstanden"
    ctl["A1"].font = TITLE
    _header(ctl, 3, ["Kenteken", "Vorige rit", "Eindstand", "Volgende rit", "Beginstand", "Verschil km"],
            [12, 12, 12, 12, 12, 12])
    if not gaps:
        ctl["A4"] = "Alle kilometerstanden sluiten op elkaar aan."
    for i, (k, a, b) in enumerate(gaps, 4):
        vals = [k, d(a["date"]), a["end_km"], d(b["date"]), b["start_km"], b["start_km"] - a["end_km"]]
        for j, val in enumerate(vals, 1):
            c = ctl.cell(row=i, column=j, value=val)
            c.border = BOX
            c.number_format = DATE if j in (2, 4) else (KM if j > 1 else "General")

    # --- wijzigingshistorie
    hist = wb.create_sheet("Wijzigingen")
    hist["A1"] = "Wijzigingen en verwijderingen van ritten"
    hist["A1"].font = TITLE
    _header(hist, 3, ["Tijdstip", "Door", "Actie", "Ritdatum", "Oud", "Nieuw"], [18, 16, 11, 12, 60, 60])
    if not history:
        hist["A4"] = "Geen wijzigingen na invoer."
    for i, h in enumerate(history, 4):
        old = _clean(json.loads(h["old_data"])) if h["old_data"] else {}
        new = _clean(json.loads(h["new_data"])) if h["new_data"] else {}
        fmt = lambda x: (f"{x.get('start_km')}-{x.get('end_km')} km, {x.get('from_addr')} > {x.get('to_addr')}, "
                         f"{kinds.get(x.get('kind'), '')}") if x else ""
        vals = [datetime.fromisoformat(h["changed_at"]), _clean(h["name"]), h["action"],
                d((old or new).get("date")), fmt(old), fmt(new)]
        for j, val in enumerate(vals, 1):
            c = hist.cell(row=i, column=j, value=val)
            c.border = BOX
            c.alignment = Alignment(wrap_text=j in (5, 6), vertical="top")
            if j == 1:
                c.number_format = "DD-MM-YYYY HH:MM"
            elif j == 4:
                c.number_format = DATE

    _formulas_to_text(wb)
    return wb
