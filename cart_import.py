#!/usr/bin/env python3

"""Bulk import IKEA cart items into Blender.

Edit CART_SOURCE_TEXT or CART_SOURCE_FILE, then run this script from Blender's
Text Editor or Python console.
"""

from __future__ import annotations

import logging
import pathlib
import re
import typing as t

import bpy
from mathutils import Vector

try:
    from .ikea_lib import IkeaApiWrapper, IkeaException
except ImportError:
    from ikea_lib import IkeaApiWrapper, IkeaException


log = logging.getLogger(__name__)


# Set this to pasted cart/share text if you want to run the script directly
# from Blender without touching any files.
CART_SOURCE_TEXT = ""

# Relative paths are resolved against this script's folder, its parent, and the
# current working directory. The repo's itemlist.txt lives one folder above the
# addon package, so "../itemlist.txt" works when the script is saved in the
# addon folder.
CART_SOURCE_FILE = pathlib.Path("../itemlist.txt")

# Change these if you want a different IKEA locale.
COUNTRY = "pl"
LANGUAGE = "pl"

# If True, quantity 1 is still imported, but duplicates are skipped.
IMPORT_ONLY_ONE_OF_EACH = False

# If True, duplicate quantities become linked collection instances.
IMPORT_DUPLICATES_AS_INSTANCES = True

# Simple placement policy so large batches stay inspectable.
PRODUCT_GAP = 3.0
DUPLICATE_GAP = 2.0


CartEntry = t.Tuple[str, int]


def resolve_source_text() -> str:
    if CART_SOURCE_TEXT.strip():
        return CART_SOURCE_TEXT

    candidates: t.List[pathlib.Path] = []
    source_file = CART_SOURCE_FILE

    if source_file.is_absolute():
        candidates.append(source_file)
    else:
        if "__file__" in globals():
            script_dir = pathlib.Path(__file__).resolve().parent
            candidates.append((script_dir / source_file).resolve())
            candidates.append((script_dir.parent / source_file).resolve())
        candidates.append((pathlib.Path.cwd() / source_file).resolve())

    for candidate in candidates:
        if candidate.exists():
            return candidate.read_text(encoding="utf-8")

    tried = "\n".join(str(path) for path in candidates)
    raise FileNotFoundError(
        "Set CART_SOURCE_TEXT or point CART_SOURCE_FILE at a readable cart file.\n"
        f"Tried:\n{tried}"
    )


def parse_cart_entries(text: str) -> t.List[CartEntry]:
    """Return [(itemNo, qty), ...] from a pasted share URL or raw item list."""

    payload = text.strip()
    match = re.search(r"receive-share/([^?\s]+)", payload)
    if match:
        payload = match.group(1)

    payload = payload.split("?", 1)[0]

    entries: t.List[CartEntry] = []
    for item_no, qty_text in re.findall(r"(\d{8})\s*:\s*(\d+)", payload):
        entries.append((item_no, max(1, int(qty_text))))

    return entries


def make_wrapper() -> IkeaApiWrapper:
    ikea = IkeaApiWrapper(COUNTRY, LANGUAGE)
    if "__file__" in globals():
        ikea.cache_dir = pathlib.Path(__file__).resolve().parent / "cache"
    return ikea


def sanitize_name(value: str) -> str:
    name = re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_")
    return name or "IKEA_Item"


def link_to_scene(obj: bpy.types.Object) -> None:
    scene_collection = bpy.context.scene.collection
    if obj.name not in scene_collection.objects:
        scene_collection.objects.link(obj)


def create_product_collection(item_no: str, imported_objects: t.Sequence[bpy.types.Object]) -> bpy.types.Collection:
    collection_name = f"IKEA_{item_no}"
    product_collection = bpy.data.collections.new(collection_name)
    bpy.context.scene.collection.children.link(product_collection)

    for obj in imported_objects:
        if obj.name not in product_collection.objects:
            product_collection.objects.link(obj)

    return product_collection


def offset_root_objects(objects: t.Sequence[bpy.types.Object], offset: Vector) -> None:
    for obj in objects:
        if obj.parent is None:
            obj.location = obj.location + offset


def create_collection_instance(
    collection: bpy.types.Collection,
    name: str,
    location: Vector,
) -> bpy.types.Object:
    instance = bpy.data.objects.new(name, None)
    instance.instance_type = "COLLECTION"
    instance.instance_collection = collection
    instance.location = location
    bpy.context.scene.collection.objects.link(instance)
    return instance


def import_one_product(
    ikea: IkeaApiWrapper,
    item_no: str,
    quantity: int,
    product_index: int,
) -> t.Tuple[str, int]:
    pip = ikea.get_pip(item_no)
    product_name = pip.get("name") or item_no
    product_label = sanitize_name(product_name)
    base_location = Vector((product_index * PRODUCT_GAP, 0.0, 0.0))

    before_objects = set(bpy.data.objects)
    model_path = ikea.get_model(item_no)

    try:
        bpy.ops.import_scene.gltf(filepath=model_path)
    except AttributeError as exc:
        raise IkeaException("Blender is missing the glTF import add-on, please enable it in Preferences") from exc

    imported_objects = [obj for obj in bpy.data.objects if obj not in before_objects]
    if not imported_objects:
        raise IkeaException(f"Import finished but no objects were created for #{item_no}")

    product_collection = create_product_collection(item_no, imported_objects)
    offset_root_objects(imported_objects, base_location)

    for obj in imported_objects:
        if obj.name not in product_collection.objects:
            product_collection.objects.link(obj)
        link_to_scene(obj)

    duplicate_count = 1 if IMPORT_ONLY_ONE_OF_EACH else quantity
    if duplicate_count > 1 and IMPORT_DUPLICATES_AS_INSTANCES:
        for duplicate_index in range(1, duplicate_count):
            instance_location = base_location + Vector((0.0, duplicate_index * DUPLICATE_GAP, 0.0))
            instance_name = f"{product_label}_{item_no}_{duplicate_index + 1:02d}"
            create_collection_instance(product_collection, instance_name, instance_location)

    log.info("Imported %s x%s", product_name, quantity)
    return product_name, quantity


def main() -> None:
    if not bpy.app.online_access:
        raise RuntimeError("Blender is set to offline mode; enable online access first")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    source_text = resolve_source_text()
    entries = parse_cart_entries(source_text)
    if not entries:
        raise RuntimeError("No cart entries found. Expected itemNo:qty pairs like 50633811:2")

    ikea = make_wrapper()

    total_requested = sum(quantity for _, quantity in entries)
    unique_items = len(entries)
    log.info("Found %s unique items and %s requested pieces", unique_items, total_requested)

    imported: t.List[str] = []
    skipped: t.List[str] = []

    for product_index, (item_no, quantity) in enumerate(entries):
        try:
            item_name, imported_quantity = import_one_product(ikea, item_no, quantity, product_index)
            imported.append(f"{item_no} x{imported_quantity} - {item_name}")
        except IkeaException as exc:
            skipped.append(f"{item_no} x{quantity} - {exc}")
            log.warning("Skipping %s x%s: %s", item_no, quantity, exc)

    print("\n".join(["Imported:", *imported]) if imported else "Imported: none")
    if skipped:
        print("\n".join(["\nSkipped:", *skipped]))


if __name__ == "__main__":
    main()