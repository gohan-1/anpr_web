"""API of the Tuning page: every stage's bots, speed and verdict, and the test runs."""
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from . import schema as docs
from . import tuning
from .models import TuningRun


def _bad(message: str, code=status.HTTP_400_BAD_REQUEST) -> Response:
    return Response({"detail": message}, status=code)


@docs.TUNING
@api_view(["GET"])
def tuning_overview(request):
    """GET ?minutes=60: per stage its bots, settings, waiting items, speed, failures and a verdict
    (which stage is the bottleneck), finished items over time, tuning notes, and every test run."""
    try:
        minutes = int(request.query_params.get("minutes", 60))
    except ValueError:
        return _bad("minutes must be a number.")
    return Response(tuning.overview(min(max(minutes, 10), 7 * 24 * 60)))


@docs.TUNING_START
@api_view(["POST"])
def tuning_start(request):
    """POST {"stage": "ocr", "name": "2 bots x 2", "minutes": 10}: start a test run of that stage
    with the settings it has now. Without minutes it runs until it is stopped."""
    minutes = request.data.get("minutes")
    if minutes is not None and (isinstance(minutes, bool) or not isinstance(minutes, int)):
        return _bad("minutes must be a whole number, or left out.")
    try:
        run = tuning.start_run(str(request.data.get("stage", "")), str(request.data.get("name") or ""),
                               minutes, request.user.get_username())
    except ValueError as exc:
        return _bad(str(exc))
    return Response({"id": run.id, "runs": tuning.runs()}, status=status.HTTP_201_CREATED)


@docs.TUNING_STOP
@api_view(["POST"])
def tuning_stop(request, pk: int):
    """POST: end a running test run now."""
    if not TuningRun.objects.filter(pk=pk).exists():
        return _bad("No such test run.", status.HTTP_404_NOT_FOUND)
    tuning.stop_run(pk)                       # already ended: nothing to do, not an error
    return Response({"runs": tuning.runs()})


@docs.TUNING_DELETE
@api_view(["DELETE"])
def tuning_delete(request, pk: int):
    """DELETE: remove a test run from the list (the pipeline's own data is not touched)."""
    deleted, _ = TuningRun.objects.filter(pk=pk).delete()
    if not deleted:
        return _bad("No such test run.", status.HTTP_404_NOT_FOUND)
    return Response(status=status.HTTP_204_NO_CONTENT)
