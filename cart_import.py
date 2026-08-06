#type: ignore
import json
import pathlib
import typing as t
import logging

import re

import bpy
from mathutils import Vector
from bpy_extras.io_utils import ImportHelper

from .ikea_lib import IkeaException
from . import _import_ikea_model, cart_link

log = logging.getLogger(__name__)

PRODUCT_GAP = 1.0
ROOT_CART_COLLECTION_NAME = "Ikea_cart"

CartEntry = t.Tuple[str, int]
LayoutEntry = t.Tuple[str, t.List[str], float, Vector]
ModelGroup = t.List[bpy.types.Object]

MODEL_INSTANCE_PROPERTY = "ikeaCartInstance"

last_attempted_cart_entries: t.List[CartEntry] = []
last_successful_cart_entries: t.List[CartEntry] = []


def _parse_cart_entries(cart_text: str) -> t.List[CartEntry]:
    entries: t.Dict[str, int] = {}
    for item_no, quantity_text in re.findall(r"(\d{8})\s*:\s*(\d+)", cart_text):
        entries[item_no] = entries.get(item_no, 0) + max(1, int(quantity_text))
    return list(entries.items())


def _sanitize_name(value: str) -> str:
    name = re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_")
    return name or "IKEA_Item"


def _subtract_cart_entries(source_entries: t.Sequence[CartEntry], remove_entries: t.Sequence[CartEntry]) -> t.List[CartEntry]:
    remaining: t.Dict[str, int] = {}
    for itemNo, quantity in source_entries:
        remaining[itemNo] = remaining.get(itemNo, 0) + quantity

    for itemNo, quantity in remove_entries:
        if itemNo not in remaining:
            continue
        remaining[itemNo] -= quantity
        if remaining[itemNo] <= 0:
            del remaining[itemNo]

    return [(itemNo, quantity) for itemNo, quantity in remaining.items() if quantity > 0]


def _ensure_scene_child_collection(collection: bpy.types.Collection) -> None:
    if collection.name not in bpy.context.scene.collection.children:
        bpy.context.scene.collection.children.link(collection)


def _get_or_create_collection(collection_name: str) -> bpy.types.Collection:
    collection = bpy.data.collections.get(collection_name)
    if collection is None:
        collection = bpy.data.collections.new(collection_name)
    _ensure_scene_child_collection(collection)
    return collection


def _move_root_objects(objects: t.Sequence[bpy.types.Object], location: Vector) -> None:
    for obj in objects:
        if not obj.parent:
            obj.location = location


def _link_objects_to_collection(objects: t.Sequence[bpy.types.Object], collection: bpy.types.Collection) -> None:
    for obj in objects:
        for obj_collection in list(obj.users_collection):
            obj_collection.objects.unlink(obj)
        collection.objects.link(obj)


def _load_layout_entries(filepath: str) -> t.List[LayoutEntry]:
    config_path = pathlib.Path(bpy.path.abspath(filepath))
    if not config_path.is_file():
        raise IkeaException(f"Layout JSON not found: {config_path}")

    try:
        with config_path.open("r", encoding="utf-8") as handle:
            raw_entries = json.load(handle)
    except json.JSONDecodeError as exc:
        raise IkeaException(f"Invalid layout JSON: {exc}") from exc

    if not isinstance(raw_entries, list):
        raise IkeaException("Layout JSON must contain a list of collections")

    entries: t.List[LayoutEntry] = []
    for index, entry in enumerate(raw_entries):
        if not isinstance(entry, list) or len(entry) != 3:
            raise IkeaException(f"Layout entry {index + 1} must be [collection name, item numbers, transform]")
        if not isinstance(entry[1], list) or not isinstance(entry[2], list) or len(entry[2]) != 4:
            raise IkeaException(f"Invalid item list or transform in layout entry {index + 1}")

        try:
            collection_name = str(entry[0]).strip()
            item_numbers = [str(item_no) for item_no in entry[1]]
            transform = entry[2]
            rotation_z = float(transform[0])
            location = Vector((float(transform[1]), float(transform[2]), float(transform[3])))
        except (TypeError, ValueError, IndexError) as exc:
            raise IkeaException(f"Invalid values in layout entry {index + 1}: {exc}") from exc
        if not collection_name:
            raise IkeaException(f"Collection name is empty in layout entry {index + 1}")
        entries.append((collection_name, item_numbers, rotation_z, location))

    return entries


def _get_cart_objects() -> t.List[bpy.types.Object]:
    root_collection = bpy.data.collections.get(ROOT_CART_COLLECTION_NAME)
    if root_collection is None:
        return []

    return [obj for obj in root_collection.all_objects if obj.get("ikeaItemName")]


def _group_imported_models() -> t.Dict[str, t.List[ModelGroup]]:
    """Index complete imported model instances by IKEA item number."""
    groups: t.Dict[t.Tuple[str, str, str], ModelGroup] = {}
    for obj in _get_cart_objects():
        item_no = str(obj.get("ikeaItemNo", ""))
        item_name = str(obj.get("ikeaItemName"))
        # New imports carry an instance id. The name fallback keeps scenes made
        # by older versions usable, while still grouping all parts of a model.
        instance_id = str(obj.get(MODEL_INSTANCE_PROPERTY) or item_name)
        groups.setdefault((item_no, item_name, instance_id), []).append(obj)

    by_item_no: t.Dict[str, t.List[ModelGroup]] = {}
    for model_objects in groups.values():
        item_no = str(model_objects[0].get("ikeaItemNo", ""))
        if item_no:
            by_item_no.setdefault(item_no, []).append(model_objects)
    return by_item_no


def _tag_model_instance(objects: t.Sequence[bpy.types.Object], instance_id: str) -> None:
    for obj in objects:
        obj[MODEL_INSTANCE_PROPERTY] = instance_id


def _apply_layout_entries(entries: t.Sequence[LayoutEntry]) -> t.Tuple[int, t.List[str]]:
    available = _group_imported_models()
    used: t.Dict[str, int] = {}
    root_collection = _get_or_create_collection(ROOT_CART_COLLECTION_NAME)
    moved_count = 0
    missing: t.List[str] = []

    for collection_name, item_numbers, rotation_z, location in entries:
        if collection_name == ROOT_CART_COLLECTION_NAME:
            raise IkeaException(f"Layout collection cannot be named {ROOT_CART_COLLECTION_NAME}")
        collection = bpy.data.collections.get(collection_name)
        if collection is None:
            collection = bpy.data.collections.new(collection_name)
        if collection.name not in root_collection.children:
            root_collection.children.link(collection)

        for item_no in item_numbers:
            model_index = used.get(item_no, 0)
            models = available.get(item_no, [])
            if model_index >= len(models):
                missing.append(item_no)
                log.warning("No unused imported model found for IKEA item %s", item_no)
                continue

            model_objects = models[model_index]
            used[item_no] = model_index + 1
            _link_objects_to_collection(model_objects, collection)
            model_set = set(model_objects)
            for obj in model_objects:
                if obj.parent not in model_set:
                    obj.rotation_mode = "XYZ"
                    obj.rotation_euler.z = rotation_z
                    obj.location = location
            moved_count += 1

    return moved_count, missing


def _create_product_collection(
    root_collection: bpy.types.Collection,
    itemNo: str,
    itemName: str,
    imported_objects: t.Sequence[bpy.types.Object],
) -> bpy.types.Collection:
    collection_name = f"IKEA_{itemNo}_{_sanitize_name(itemName)}"
    product_collection = bpy.data.collections.get(collection_name)
    if product_collection is None:
        product_collection = bpy.data.collections.new(collection_name)

    if product_collection.name not in root_collection.children:
        root_collection.children.link(product_collection)

    _link_objects_to_collection(imported_objects, product_collection)

    return product_collection


def _copy_object_hierarchy(objects: t.Sequence[bpy.types.Object]) -> t.List[bpy.types.Object]:
    original_to_copy: t.Dict[bpy.types.Object, bpy.types.Object] = {}
    for obj in objects:
        obj_copy = obj.copy()
        if obj.data is not None:
            obj_copy.data = obj.data
        original_to_copy[obj] = obj_copy

    for original, duplicate in original_to_copy.items():
        if original.parent in original_to_copy:
            duplicate.parent = original_to_copy[original.parent]

    return list(original_to_copy.values())


def _duplicate_product_collection(
    product_collection: bpy.types.Collection,
    imported_objects: t.Sequence[bpy.types.Object],
    quantity: int,
    duplicate_offset: Vector,
) -> None:
    base_instance_id = str(imported_objects[0].get(MODEL_INSTANCE_PROPERTY)) if imported_objects else product_collection.name
    for duplicate_index in range(1, quantity):
        duplicate_objects = _copy_object_hierarchy(imported_objects)
        _tag_model_instance(duplicate_objects, f"{base_instance_id}:{duplicate_index}")
        for duplicate_object in duplicate_objects:
            if duplicate_object.parent is None:
                duplicate_object.location = duplicate_object.location + (duplicate_offset * duplicate_index)
        _link_objects_to_collection(duplicate_objects, product_collection)


class IkeaCartImportOperator(bpy.types.Operator):
    """
    Import every product from a pasted IKEA cart/share link.
    """

    bl_idname = "ikea.import_cart"
    bl_label = "Import Cart"

    def execute(self, context) -> t.Set[str]:
        global last_attempted_cart_entries, last_successful_cart_entries

        if not bpy.app.online_access:
            self.report({"ERROR"}, "IKEA Browser requires online access")
            return {"CANCELLED"}

        cart_text = context.window_manager.ikea_cart_link.strip()
        if not cart_text:
            self.report({"ERROR"}, "Paste an IKEA cart/share link first")
            return {"CANCELLED"}

        entries = _parse_cart_entries(cart_text)
        if not entries:
            self.report({"ERROR"}, "No item numbers found in the pasted link")
            return {"CANCELLED"}

        last_attempted_cart_entries = list(entries)
        last_successful_cart_entries = []
        cart_link.last_failed_cart_entries = []
        cart_link.last_failed_cart_link = ""
        include_instances = context.window_manager.ikea_cart_include_instances
        place_origin = context.window_manager.ikea_cart_place_origin
        offset_distance = context.window_manager.ikea_cart_offset_distance
        root_collection = _get_or_create_collection(ROOT_CART_COLLECTION_NAME)
        imported_count = 0
        skipped: t.List[str] = []
        placement_index = 0

        for itemNo, quantity in entries:
            try:
                itemName, imported_objects = _import_ikea_model(itemNo)
                _tag_model_instance(imported_objects, f"{itemNo}:{imported_objects[0].as_pointer()}")
                base_location = Vector((0.0, 0.0, 0.0)) if place_origin else Vector((placement_index * offset_distance, 0.0, 0.0))
                _move_root_objects(imported_objects, base_location)
                product_collection = _create_product_collection(root_collection, itemNo, itemName, imported_objects)

                if include_instances and quantity > 1:
                    _duplicate_product_collection(
                        product_collection,
                        imported_objects,
                        quantity,
                        Vector((0.0, PRODUCT_GAP, 0.0)),
                    )

                imported_count += 1
                last_successful_cart_entries.append((itemNo, quantity))
                placement_index += 1
            except IkeaException as e:
                skipped.append(f"{itemNo} x{quantity}: {e}")
                log.warning("Skipping %s x%s: %s", itemNo, quantity, e)

        cart_link.last_failed_cart_entries = _subtract_cart_entries(last_attempted_cart_entries, last_successful_cart_entries)

        if skipped:
            self.report({"WARNING"}, f"Imported {imported_count} products, skipped {len(skipped)}")
            for skipped_entry in skipped:
                log.warning("%s", skipped_entry)
        else:
            self.report({"INFO"}, f"Imported {imported_count} products")

        return {"FINISHED"}


class IkeaCartApplyLayoutOperator(bpy.types.Operator, ImportHelper):
    """
    Group imported IKEA models and apply a collection layout JSON file.
    """

    bl_idname = "ikea.apply_cart_layout"
    bl_label = "Import Layout JSON"

    filename_ext = ".json"
    filter_glob: bpy.props.StringProperty(default="*.json", options={"HIDDEN"})  # type: ignore

    def execute(self, context) -> t.Set[str]:
        try:
            entries = _load_layout_entries(self.filepath)
            moved_count, missing = _apply_layout_entries(entries)
        except IkeaException as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}

        if moved_count == 0:
            self.report({"WARNING"}, "No matching imported IKEA models were found")
        elif missing:
            self.report({"WARNING"}, f"Moved {moved_count} model(s); {len(missing)} item occurrence(s) not found")
        else:
            self.report({"INFO"}, f"Grouped and moved {moved_count} model(s)")

        return {"FINISHED"}


class IkeaCartImportPanel(bpy.types.Panel):
    bl_label = "IKEA Cart Import"
    bl_idname = "OBJECT_PT_ikea_cart_import"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "IKEA"

    def draw(self, context) -> None:
        if not bpy.app.online_access:
            self.layout.label(text="Blender is set to offline mode")
            return

        layout = self.layout
        layout.prop(context.window_manager, "ikea_cart_link", text="")
        layout.prop(context.window_manager, "ikea_cart_include_instances")
        layout.prop(context.window_manager, "ikea_cart_place_origin")
        if not context.window_manager.ikea_cart_place_origin:
            layout.prop(context.window_manager, "ikea_cart_offset_distance")
        layout.operator(IkeaCartImportOperator.bl_idname, text="Import Cart")
        layout.operator(IkeaCartApplyLayoutOperator.bl_idname, text="Import Layout JSON")


classes = (
    IkeaCartApplyLayoutOperator,
    IkeaCartImportOperator,
    IkeaCartImportPanel,
)


def register() -> None:
    bpy.types.WindowManager.ikea_cart_link = bpy.props.StringProperty(
        name="Cart Link", default="", options={"SKIP_SAVE"}
    )
    bpy.types.WindowManager.ikea_cart_include_instances = bpy.props.BoolProperty(
        name="Include instanced duplicates", default=True, options={"SKIP_SAVE"}
    )
    bpy.types.WindowManager.ikea_cart_place_origin = bpy.props.BoolProperty(
        name="Place all at world origin", default=False, options={"SKIP_SAVE"}
    )
    bpy.types.WindowManager.ikea_cart_offset_distance = bpy.props.FloatProperty(
        name="Offset distance", default=PRODUCT_GAP, min=0.0, soft_max=100.0, options={"SKIP_SAVE"}
    )
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister() -> None:
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
    del bpy.types.WindowManager.ikea_cart_link
    del bpy.types.WindowManager.ikea_cart_include_instances
    del bpy.types.WindowManager.ikea_cart_place_origin
    del bpy.types.WindowManager.ikea_cart_offset_distance
