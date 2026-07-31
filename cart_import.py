import typing as t
import logging
import re

import bpy
from mathutils import Vector

from .ikea_lib import IkeaException
from . import _import_ikea_model, cart_link

log = logging.getLogger(__name__)

PRODUCT_GAP = 1.0
ROOT_CART_COLLECTION_NAME = "Ikea_cart"

CartEntry = t.Tuple[str, int]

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
    for duplicate_index in range(1, quantity):
        duplicate_objects = _copy_object_hierarchy(imported_objects)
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


classes = (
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
