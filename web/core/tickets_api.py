"""API of the ticket pages: every folder by what happened to it (trip, llm, manual, discard, wrong direction, failed)."""
from pathlib import Path

from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from . import tickets
from .models import IntakeImage

ERROR = inline_serializer("TicketError", {"detail": serializers.CharField()})
TYPE = OpenApiParameter("kind", str, OpenApiParameter.PATH, enum=list(tickets.TYPES), description="Ticket type")


def _bad(message: str, code=status.HTTP_400_BAD_REQUEST) -> Response:
    return Response({"detail": message}, status=code)


@extend_schema(tags=["Tickets"], operation_id="tickets_overview", summary="Every ticket type: how many, today, the last 14 days",
               responses={200: OpenApiTypes.OBJECT})
@api_view(["GET"])
def ticket_overview(request):
    return Response(tickets.overview())


@extend_schema(
    tags=["Tickets"], operation_id="tickets_list_of_type", summary="One page of one ticket type, newest first, 50 a page",
    description="`numbers.subs` are the type's sub-filters with their counts; pass one as `sub`.",
    parameters=[TYPE, OpenApiParameter("sub", str, description="A sub-filter of the type, e.g. open (manual), unsent (trip)"),
                OpenApiParameter("q", str, description="Part of a folder name, plate number, location, gate or camera"),
                OpenApiParameter("from", str, description="First day, 2026-12-09"),
                OpenApiParameter("to", str, description="Last day, 2026-12-09"),
                OpenApiParameter("page", int, description="Page number, from 1")],
    responses={200: OpenApiTypes.OBJECT, 400: ERROR, 404: ERROR})
@api_view(["GET"])
def ticket_list(request, kind: str):
    if kind not in tickets.TYPES:
        return _bad("No such ticket type.", status.HTTP_404_NOT_FOUND)
    p = request.query_params
    try:
        page = int(p.get("page", 1))
    except ValueError:
        return _bad("page must be a number.")
    try:
        return Response(tickets.listing(kind, p.get("sub", ""), p.get("q", "").strip(), page,
                                        p.get("from", ""), p.get("to", "")))
    except ValueError as exc:
        return _bad(str(exc))


@extend_schema(tags=["Tickets"], operation_id="tickets_one", summary="One ticket: images with the OCR answers, LLM requests, manual visits, trip, timeline",
               responses={200: OpenApiTypes.OBJECT, 404: ERROR})
@api_view(["GET"])
def ticket_detail(request, pk: int):
    try:
        return Response(tickets.detail(pk))
    except LookupError as exc:
        return _bad(str(exc), status.HTTP_404_NOT_FOUND)


@extend_schema(exclude=True)
@api_view(["GET"])
def ticket_image(request, pk: int):
    """The image file of one image of a ticket."""
    path = Path(get_object_or_404(IntakeImage, pk=pk).path)
    if not path.is_file():
        raise Http404("Image file is not available")
    return FileResponse(open(path, "rb"))
