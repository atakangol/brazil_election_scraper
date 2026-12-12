"""Fake RIK CSV payloads and a fake fetcher (no network)."""

from __future__ import annotations

import csv
import io

from rik_scraper.rikhttp import HttpResponse

HEADER = ["bm_uid", "bm_broj", "bm_naziv", "opstina", "sifra_opstine", "okrug_region", "sifra_okruga_regiona",
          "upisani_biraci", "glasali_biraci", "listici_u_kutiji", "vazeci_glasovi", "nevazeci_listici",
          "vreme_unosa_rezultata", "lista_1", "lista_2", "lista_3", "zapisnik_link", "korekcija_dokument_link"]


def station(mun, num, *, votes=None, link=""):
    row = {h: "" for h in HEADER}
    row.update(bm_uid=f"{mun}-{num}", bm_broj=str(num), bm_naziv=f"OŠ {num}", opstina="Град Ниш",
               sifra_opstine=str(mun), okrug_region="Нишавски", sifra_okruga_regiona="20", upisani_biraci="1000")
    if votes is not None:
        a, b, c = votes
        row.update(glasali_biraci=str(a + b + c + 5), listici_u_kutiji=str(a + b + c + 5),
                   vazeci_glasovi=str(a + b + c), nevazeci_listici="5", lista_1=str(a), lista_2=str(b), lista_3=str(c))
    row["zapisnik_link"] = link
    return row


def csv_bytes(rows) -> bytes:
    buf = io.StringIO(newline="")
    w = csv.DictWriter(buf, fieldnames=HEADER, lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    return b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8")


class FakeFetcher:
    """Serves a queue of responses for GET; HEAD answers from a dict."""

    def __init__(self, payloads, heads=None):
        self.payloads = list(payloads)
        self.heads = heads if heads is not None else {}
        self.calls = []

    def __call__(self, method, url, headers, timeout):
        self.calls.append((method, url))
        if method == "HEAD":
            return self.heads.get(url, HttpResponse(404, {}, b"", url))
        item = self.payloads.pop(0) if len(self.payloads) > 1 else self.payloads[0]
        if isinstance(item, HttpResponse):
            return item
        if isinstance(item, Exception):
            raise item
        return HttpResponse(200, {"content-type": "text/csv; charset=utf-8",
                                  "content-disposition": 'attachment; filename="20:15:00_27.12.2026.csv"'}, item, url)


class Clock:
    def __init__(self, times):
        self.times = list(times)

    def __call__(self):
        return self.times.pop(0)
