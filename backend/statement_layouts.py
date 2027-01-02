"""Coordinate-based extraction for statements with separate credit and debit columns."""
import re

import pandas as pd


def extract_available_balance_statement(pdf):
    """Return None for other layouts. Avoid table row splits in multi-line PDFs."""
    if not pdf.pages:
        return None
    tables = pdf.pages[0].find_tables()
    if not tables:
        return None
    table = tables[0]
    header = [str(c or "").lower().strip() for c in table.extract()[0]]
    required = ("date", "description", "credit", "debit", "available balance")
    indices = {}
    for label in required:
        match = next((i for i, value in enumerate(header) if label in value), None)
        if match is None or table.rows[0].cells[match] is None:
            return None
        indices[label] = match
    cells = {key: table.rows[0].cells[index] for key, index in indices.items()}
    date_left, _, date_right, _ = cells["date"]
    desc_left, _, desc_right, _ = cells["description"]
    if not date_right <= desc_left < desc_right <= cells["credit"][0]:
        return None

    def amount(words, cell):
        left, _, right, _ = cell
        value = "".join(w["text"] for w in words if left <= w["x0"] < right)
        value = re.sub(r"[^0-9.\-]", "", value)
        try:
            return float(value) if value else None
        except ValueError:
            return None

    result = []
    for page_index, page in enumerate(pdf.pages):
        if abs(page.width - pdf.pages[0].width) > 1:
            raise ValueError("Inconsistent statement page width")
        lines = []
        for word in sorted(page.extract_words(), key=lambda w: (w["top"], w["x0"])):
            if not lines or abs(word["top"] - lines[-1][0]) > 3:
                lines.append((word["top"], []))
            lines[-1][1].append(word)
        anchors = []
        for y, words in lines:
            date = " ".join(w["text"] for w in words if date_left <= w["x0"] < date_right)
            if re.fullmatch(r"\d{1,2} [A-Za-z]{3,9} \d{4}", date):
                anchors.append((y, words, date))
        if not anchors:
            if page_index == 0:
                return None
            raise ValueError("Statement page has no dated rows")
        for i, (y, words, date) in enumerate(anchors):
            credit = amount(words, cells["credit"])
            debit = amount(words, cells["debit"])
            balance = amount(words, cells["available balance"])
            if bool(credit) == bool(debit) or balance is None:
                raise ValueError("Statement row has incomplete financial columns")
            end = anchors[i + 1][0] if i + 1 < len(anchors) else page.height - 45
            description = " ".join(
                w["text"] for line_y, line in lines if y <= line_y < end
                for w in line if desc_left <= w["x0"] < desc_right
            ).strip()
            parsed_date = pd.to_datetime(date, dayfirst=True, errors="raise")
            result.append({
                "date": parsed_date.strftime("%Y-%m-%d"),
                "description": description or "Bank Transaction",
                "amount": abs(credit or debit),
                "type": "income" if credit else "expense",
                "balance": balance,
                "balance_observed": True,
            })
        # pdfplumber caches page objects and text maps. Release them as we
        # progress so long statements do not retain every page's layout.
        page.close()
    return result


def balance_warnings(rows):
    """Check consecutive observed balances in chronological statement order."""
    if any(a["date"] > b["date"] for a, b in zip(rows, rows[1:])):
        return []
    mismatches = 0
    for previous, current in zip(rows, rows[1:]):
        if not previous.get("balance_observed") or not current.get("balance_observed"):
            continue
        signed = current["amount"] if current["type"] == "income" else -current["amount"]
        if abs(previous["balance"] + signed - current["balance"]) > 0.02:
            mismatches += 1
    if not mismatches:
        return []
    return [f"{mismatches} consecutive balance checks do not match. Review the statement before importing."]
