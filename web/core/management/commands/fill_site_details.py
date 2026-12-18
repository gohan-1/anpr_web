"""
Fills location, gate and camera for folders that were registered BEFORE those fields existed.
Reads each folder's .json file again from disk; nothing else of the folder is changed, and no
folder is processed again. Folders that already have a location are skipped.

    python manage.py fill_site_details              # every folder without a location
    python manage.py fill_site_details --limit 500  # at most 500 folders
    python manage.py fill_site_details --camera     # the camera's own plate read (camera_plate_*, camera_message)
                                                    # of every folder that has none yet
    python manage.py fill_site_details --transaction   # transaction id, trigger type, camera focus flags

Safe to run again, and while the bots are running.
"""
from django.core.management.base import BaseCommand

from core.models import IntakeFolder
from core.safety import require_writable
from pipeline.direction import read_camera_plate, read_site, read_transaction
from services.reader.scanner import read_camera_json


class Command(BaseCommand):
    help = "Fill location, gate and camera of already registered folders from their .json files"

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=0, help="at most this many folders (default: all)")
        parser.add_argument("--camera", action="store_true",
                            help="fill the camera's own plate read instead of location / gate / camera")
        parser.add_argument("--transaction", action="store_true",
                            help="fill the transaction id, trigger type and focus flags instead")

    def handle(self, *args, **o):
        require_writable("fill the location of folders")
        if o["transaction"]:
            read, todo = read_transaction, IntakeFolder.objects.filter(transaction_id="")
        elif o["camera"]:
            read, todo = read_camera_plate, IntakeFolder.objects.filter(camera_plate_number="", camera_message="")
        else:
            read, todo = read_site, IntakeFolder.objects.filter(location="", entrance="", camera_ip="")
        todo = todo.order_by("id")
        if o["limit"]:
            todo = todo[:o["limit"]]
        filled = no_file = nothing = 0
        for folder in todo.iterator(chunk_size=500):
            try:
                _, content = read_camera_json(folder.path)
            except OSError:                                # the folder is no longer on disk
                content = None
            if content is None:
                no_file += 1
                continue
            site = read(content)
            if not any(site.values()):
                nothing += 1
                continue
            IntakeFolder.objects.filter(pk=folder.pk).update(**site)
            filled += 1
        self.stdout.write(self.style.SUCCESS(
            f"Filled {filled} folder(s). {no_file} had no readable .json file on disk, "
            f"{nothing} had a file without these values."))
