"""Fill in French list prices and reimbursement rates from the official BDPM files.

Source: Base de données publique des médicaments (free reuse, on condition that the
source and update date are shown and the data is not altered).

For each drug that has a French entry (countries.FR), writes countries.FR.price.
It never guesses, and leaves the file untouched when:
  - BDPM has no price (hospital medicines, price not set yet)
  - price.public is false (set by hand, e.g. Kisqali: not reimbursed in the
    indication tracked, so the price of its other indication must not be shown)
  - a pack or price cannot be read safely (reported, to check by hand)

Standard library only.

  python scripts/fetch_fr_prices.py              # every drug
  python scripts/fetch_fr_prices.py --dry-run    # show the result, write nothing
  python scripts/fetch_fr_prices.py alecensa     # one or more drug ids
"""
import datetime
import json
import re
import sys
import time
import urllib.request
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DRUGS = ROOT / "data" / "drugs"
BASE = "https://base-donnees-publique.medicaments.gouv.fr"
AGENT = "open-data-price-script/1.0"
PAUSE = 3  # seconds between requests
FORMS = [("comprimés dispersibles", "dispersible tablets"), ("comprimé", "tablets"), ("gélule", "capsules")]


def fetch(path):
    req = urllib.request.Request(BASE + path, headers={"User-Agent": AGENT})
    with urllib.request.urlopen(req, timeout=60) as res:
        raw = res.read()
    time.sleep(PAUSE)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:  # some BDPM files are still in the older Windows encoding
        return raw.decode("cp1252", errors="replace")


def table(text, columns):
    rows = [line.split("\t") for line in text.splitlines() if line.strip()]
    if len(rows) < 1000 or any(len(r) != columns for r in rows):
        raise SystemExit("BDPM file format has changed: nothing written.")
    return rows


def amount(text):
    """BDPM writes 3836.60 as '3,836,60': the last comma is the decimal mark."""
    if not re.fullmatch(r"\d{1,3}(,\d{3})*,\d{2}", text):
        raise ValueError(f"unexpected price '{text}'")
    whole, cents = text.rsplit(",", 1)
    return Decimal(whole.replace(",", "") + "." + cents)


def describe(name, pack):
    """('EZMEKLY 1 mg, gélules', '... de 42 gélule(s)') -> (strength, units, form)"""
    strength = re.search(r"(\d+(?:,\d+)?) ?mg\b(?!/)", name)
    form = next((en for fr, en in FORMS if fr in name.lower()), None)
    units = (re.search(r"(\d+) \(\d+ ?x ?\d+\)", pack)  # 224 (4x56)
             or re.search(r"de (\d+) (?:comprimé|gélule)", pack))
    if not (strength and form and units):
        raise ValueError(f"cannot read pack '{name} / {pack}'")
    return strength.group(1).replace(",", "."), int(units.group(1)), form


def french_price(brand, products, packs, updated):
    """The price block for one brand, or None when BDPM has no price for it."""
    found = []
    for product in products:
        if not re.match(re.escape(brand) + r"\b", product[1], re.I):
            continue
        for p in packs.get(product[0], []):
            on_market = p[3] == "Présentation active" and p[4] == "Déclaration de commercialisation"
            if not on_market or not p[9]:
                continue
            price, with_fee, fee = amount(p[9]), amount(p[10]), amount(p[11])
            if price + fee != with_fee:
                raise ValueError(f"price and fee do not add up for pack {p[6]}")
            strength, units, form = describe(product[1], p[2])
            found.append((Decimal(strength), units, form, price, with_fee, p[8].replace(" ", ""), product[0]))
    if not found:
        return None
    found.sort()
    rates = sorted({f[5] for f in found if f[5]})
    if len(rates) > 1:
        raise ValueError(f"several reimbursement rates: {rates}")
    cheapest = min(f[3] for f in found)
    with_fee = "; ".join(dict.fromkeys(f"€{f[4]:,.2f}" for f in found))
    day = f"{updated.day} {updated:%b %Y}"
    return {
        "public": True,
        "value": "; ".join(f"€{f[3]:,.2f} per pack of {f[1]} {f[2]} ({f[0]} mg)" for f in found),
        "type": f"Public price excluding dispensing fee ({with_fee} including fee); "
                + (f"reimbursement rate {rates[0]}" if rates else "no reimbursement rate listed"),
        "date": updated.isoformat(),
        "source": f"Base de données publique des médicaments (price file updated {day})",
        "source_url": f"{BASE}/medicament/{found[0][6]}/extrait",
        "note": "Confidential CEPS discounts are not public.",
        "value_short": ("from " if len({f[3] for f in found}) > 1 else "") + f"€{cheapest:,.2f} / pack",
    }


def main(args):
    dry = "--dry-run" in args
    ids = [a for a in args if not a.startswith("--")]
    files = [DRUGS / f"{i}.json" for i in ids] if ids else sorted(DRUGS.glob("*.json"))

    page = re.sub(r"\s+", " ", fetch("/telechargement"))
    found = re.search(r"Fichier des présentations \(Date de mise à jour : (\d\d)/(\d\d)/(\d{4})", page)
    if not found:
        raise SystemExit("BDPM update date not found: nothing written.")
    updated = datetime.date(int(found[3]), int(found[2]), int(found[1]))
    products = table(fetch("/download/file/CIS_bdpm.txt"), 12)
    packs = {}
    for row in table(fetch("/download/file/CIS_CIP_bdpm.txt"), 13):
        packs.setdefault(row[0], []).append(row)

    for path in files:
        if path.name == "index.json":
            continue
        drug = json.loads(path.read_text(encoding="utf-8"))
        france = drug.get("countries", {}).get("FR")
        try:
            price = french_price(drug["brand"], products, packs, updated)
        except ValueError as e:
            print(f"{path.stem}: CHECK BY HAND ({e})")
            continue
        if price is None:
            print(f"{path.stem}: no price in BDPM")
        elif france is None:
            print(f"{path.stem}: PRICE FOUND but no French entry yet, add countries.FR first: {price['value']}")
        elif (france.get("price") or {}).get("public") is False:
            print(f"{path.stem}: marked 'not public' by hand, left as is")
        elif france.get("price") == price:
            print(f"{path.stem}: already up to date")
        else:
            france["price"] = price
            if not dry:
                path.write_text(json.dumps(drug, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
            print(f"{path.stem}: {'would update' if dry else 'updated'}: {price['value']} | {price['type']}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(sys.argv[1:])
