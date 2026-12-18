"""
COUNT ONLY, changes nothing: of the folders the OCR sent to TRIP, how many would each extra check
(pipeline/trip_checks.py) have stopped? Run it before switching any of those checks on.

    python manage.py trip_check_report                 # last 7 days
    python manage.py trip_check_report --days 30 --examples 10
    python manage.py trip_check_report --min-engines 3 --min-char 90     # try other limits

For every trip folder it reads PAR's saved answer of the image the decision used (the folder's plate,
highest confidence) and checks it. Open the example folders on the Compare / Folders page to see whether
a check was right to stop them.
"""
from collections import Counter, defaultdict
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from core.models import IntakeImage
from pipeline import trip_checks


def collect(days: int, min_engines: int, min_char: float) -> dict:
    """The counts, as a dict (also used by the test)."""
    since = timezone.now() - timedelta(days=days)
    rows = (IntakeImage.objects
            .filter(folder__ocr_route="trip", folder__read_at__gte=since, stage="read")
            .exclude(plate_number="")
            .order_by("folder_id", "-confidence", "id")
            .values_list("folder_id", "folder__name", "plate_code", "plate_number",
                         "folder__plate_code", "folder__plate_number", "api_response"))
    best = {}                                        # folder id -> (name, answer) of the image the decision used
    for folder_id, name, code, number, f_code, f_number, answer in rows.iterator(chunk_size=500):
        same_as_folder = (code, number) == (f_code, f_number)
        kept = best.get(folder_id)
        if kept is None or (same_as_folder and not kept[2]):     # rows come most confident first
            best[folder_id] = (name, answer, same_as_folder)

    fails, missing, cities = Counter(), Counter(), Counter()
    examples = defaultdict(list)
    any_fail = 0
    for name, answer, _ in best.values():
        seen = trip_checks.look(answer, min_engines, min_char)
        missing.update(seen["missing"])
        fails.update(seen["fails"])
        for check in seen["fails"]:
            examples[check].append(name)
        if "city_not_in_list" in seen["fails"]:
            cities[seen["city"] or "(none)"] += 1
        if seen["fails"]:
            any_fail += 1
            examples["any"].append(name)
    return {"days": days, "trips": len(best), "fails": dict(fails), "any": any_fail, "missing": dict(missing),
            "cities": dict(cities), "examples": dict(examples)}


class Command(BaseCommand):
    help = "Count only: how many past trips each extra trip check would have stopped"

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=7, help="look at trips of the last N days (default 7)")
        parser.add_argument("--examples", type=int, default=5, help="folder names shown per check (default 5)")
        parser.add_argument("--min-engines", type=int, default=trip_checks.MIN_ENGINES)
        parser.add_argument("--min-char", type=float, default=trip_checks.MIN_CHAR_CONF)

    def handle(self, *args, days, examples, min_engines, min_char, **options):
        r = collect(days, min_engines, min_char)
        out = self.stdout.write
        total = r["trips"]

        def pct(n):
            return f"{n:>6}  ({100 * n / total:.1f}%)" if total else f"{n:>6}"

        out(f"Trips in the last {days} day(s): {total}   (count only, nothing was changed)")
        if not total:
            return
        labels = {**trip_checks.CHECKS, "few_engines": f"engine_matched below {min_engines}",
                  "low_char": f"a character below {min_char:g}"}
        for check, label in labels.items():
            out(f"  {label:<28}: {pct(r['fails'].get(check, 0))}")
            if check == "city_not_in_list" and r["cities"]:
                out("      " + ", ".join(f"{c} {n}" for c, n in sorted(r["cities"].items(), key=lambda x: -x[1])))
        out(f"  {'fails ANY check':<28}: {pct(r['any'])}")
        if r["missing"]:
            out("Not in PAR's answer (not counted as failing): "
                + ", ".join(f"{k} {n}" for k, n in r["missing"].items()))
        if examples:
            out("\nExamples (open them on the Compare / Folders page):")
            for check, names in r["examples"].items():
                out(f"  {labels.get(check, 'fails any check')}: {', '.join(names[:examples])}")
