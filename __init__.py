import typing as t
import pathlib
import logging
import re

import bpy
import bpy.utils.previews  # type: ignore
from mathutils import Vector

from .ikea_lib import IkeaApiWrapper, IkeaException


log = logging.getLogger(__name__)
thumbs = bpy.utils.previews.new()
ikea = IkeaApiWrapper("pl", "pl")
search_results = []

PRODUCT_GAP = 1.0
# DUPLICATE_GAP = PRODUCT_GAP
ROOT_CART_COLLECTION_NAME = "Ikea_cart"
IKEA_CART_URL_PREFIX = "https://www.ikea.com/{country}/{language}/favourites/receive-share/"
LOCALE_CURRENCY_MAP = {
    # "ie": "EUR",
    "pl": "PLN",
    "ie": "EUR",
}


CartEntry = t.Tuple[str, int]

last_failed_cart_entries: t.List[CartEntry] = []
last_attempted_cart_entries: t.List[CartEntry] = []
last_successful_cart_entries: t.List[CartEntry] = []
last_scene_cart_entries: t.List[CartEntry] = []
last_scene_cart_link = ""
last_scene_total_price = ""
last_scene_price_breakdown = ""
last_failed_cart_link = ""


def _get_thumbnail_icon(itemNo: str, url: str) -> int:
    if itemNo not in thumbs:
        if not bpy.app.online_access:
            # this function _should_ never be called without online access,
            # but just in case, let's make extra sure we never make network
            # calls without it.
            raise IkeaException("Can't load thumbnail without internet access")
        filename = ikea.get_thumbnail(itemNo, url)
        ip = thumbs.load(itemNo, filename, "IMAGE")

        # it appears that images don't always fully load when thumbs.load()
        # is called, but accessing the image_size property forces the image
        # to load fully???
        if ip.image_size[0] == 0 or ip.image_size[1] == 0:
            log.warning(f"Thumbnail {itemNo} is empty")

    return thumbs[itemNo].icon_id


def _parse_cart_entries(cart_text: str) -> t.List[CartEntry]:
    entries: t.Dict[str, int] = {}
    for item_no, quantity_text in re.findall(r"(\d{8})\s*:\s*(\d+)", cart_text):
        entries[item_no] = entries.get(item_no, 0) + max(1, int(quantity_text))
    return list(entries.items())


def _sanitize_name(value: str) -> str:
    name = re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_")
    return name or "IKEA_Item"


def _locale_currency_code(country: str) -> str:
    return LOCALE_CURRENCY_MAP.get(country.lower(), country.upper())


def _format_cart_link(entries: t.Iterable[CartEntry]) -> str:
    counts: t.Dict[str, int] = {}
    for itemNo, quantity in entries:
        if quantity > 0:
            counts[itemNo] = counts.get(itemNo, 0) + quantity

    item_parts = [f"{itemNo}:{quantity}" for itemNo, quantity in sorted(counts.items())]
    payload = ",".join(item_parts)
    return IKEA_CART_URL_PREFIX.format(country=ikea.country, language=ikea.language) + payload + "?source=cart"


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


def _parse_price_value(price: t.Any) -> float:
    if isinstance(price, (int, float)):
        return float(price)

    text = str(price).strip()
    if not text:
        return 0.0

    text = text.replace(",-", "")

    cleaned = re.sub(r"[^0-9,.-]", "", text)
    if not cleaned:
        return 0.0

    if "," in cleaned and "." not in cleaned:
        cleaned = cleaned.replace(".", "").replace(",", ".")
    else:
        cleaned = cleaned.replace(",", "")

    try:
        return float(cleaned)
    except ValueError:
        log.warning("Could not parse price value: %r", price)
        return 0.0


def _format_price_value(amount: float) -> str:
    return f"{amount:.2f}"


def _format_price_breakdown(totals: t.Dict[str, float]) -> str:
    if not totals:
        return ""
    parts = [f"{currency}: {_format_price_value(amount)}" for currency, amount in sorted(totals.items())]
    return " | ".join(parts)


def _ensure_scene_child_collection(collection: bpy.types.Collection) -> None:
    if collection.name not in bpy.context.scene.collection.children:
        bpy.context.scene.collection.children.link(collection)


def _get_or_create_collection(collection_name: str) -> bpy.types.Collection:
    collection = bpy.data.collections.get(collection_name)
    if collection is None:
        collection = bpy.data.collections.new(collection_name)
    _ensure_scene_child_collection(collection)
    return collection


def _collect_scene_ikea_models(context) -> t.List[CartEntry]:
    counts: t.Dict[str, int] = {}
    for obj in context.scene.objects:
        item_no = obj.get("ikeaItemNo")
        if not item_no:
            continue
        if obj.parent and obj.parent.get("ikeaItemNo") == item_no:
            continue
        counts[item_no] = counts.get(item_no, 0) + 1

    entries: t.List[CartEntry] = sorted(counts.items(), key=lambda entry: entry[0])
    return entries


def _scene_models_to_price_breakdown(context) -> t.Dict[str, float]:
    totals: t.Dict[str, float] = {}
    for obj in context.scene.objects:
        item_no = obj.get("ikeaItemNo")
        if not item_no:
            continue
        if obj.parent and obj.parent.get("ikeaItemNo") == item_no:
            continue

        item_price = obj.get("ikeaItemPrice")
        item_country = str(obj.get("ikeaItemCountry") or ikea.country)
        item_currency = _locale_currency_code(item_country)
        if item_price is None:
            try:
                pip = ikea.get_pip(item_no)
                item_price = pip.get("price")
            except IkeaException:
                item_price = None

        price_value = _parse_price_value(item_price) if item_price is not None else 0.0
        totals[item_currency] = totals.get(item_currency, 0.0) + price_value

    return totals


def _import_ikea_model(itemNo: str, itemName: t.Optional[str] = None) -> t.Tuple[str, t.List[bpy.types.Object]]:
    pip = ikea.get_pip(itemNo)
    if itemName is None:
        itemName = pip.get("name") or itemNo

    before_objects = set(bpy.data.objects)
    try:
        bpy.ops.import_scene.gltf(filepath=ikea.get_model(itemNo))
    except AttributeError as exc:
        raise IkeaException("Blender is missing the glTF import add-on, please enable it in Preferences") from exc
    except RuntimeError as e:
        if "libextern_draco" in str(e):
            raise IkeaException(
                "libextern_draco error. This is a problem with blender itself, and should be fixed in the latest release, please upgrade.\n\n"
                + str(e)
            ) from e
        raise

    imported_objects = [obj for obj in bpy.data.objects if obj not in before_objects]
    if not imported_objects:
        raise IkeaException(f"Import finished but no objects were created for #{itemNo}")

    for obj in imported_objects:
        assert isinstance(obj, bpy.types.Object)
        obj["ikeaItemNo"] = itemNo
        obj["ikeaItemName"] = itemName
        obj["ikeaItemPrice"] = str(pip.get("price", ""))
        obj["ikeaItemCountry"] = ikea.country
        obj["ikeaItemLanguage"] = ikea.language
        obj.name = itemName + "_" + ikea.format_item_no(obj["ikeaItemNo"])

    return itemName, imported_objects


def _move_root_objects(objects: t.Sequence[bpy.types.Object], location: Vector) -> None:
    for obj in objects:
        if not obj.parent:
            obj.location = location


def _link_objects_to_collection(objects: t.Sequence[bpy.types.Object], collection: bpy.types.Collection) -> None:
    for obj in objects:
        for obj_collection in list(obj.users_collection):
            obj_collection.objects.unlink(obj)
        collection.objects.link(obj)


def _create_product_collection(root_collection: bpy.types.Collection, itemNo: str, itemName: str, imported_objects: t.Sequence[bpy.types.Object]) -> bpy.types.Collection:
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


def _init(self, context):
    """
    Configure global things - gets called once on startup and then again
    whenever the preferences are changed.
    """
    global ikea
    prefs = bpy.context.preferences.addons[__package__].preferences
    addon_dir = pathlib.Path(bpy.utils.extension_path_user(__package__))

    ikea = IkeaApiWrapper(prefs.country, prefs.language)
    ikea.cache_dir = addon_dir / "cache"

    logging.basicConfig(
        level=logging.DEBUG if prefs.debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    log.info("Initialized IKEA Browser")


class IkeaBrowserPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__
    country: bpy.props.StringProperty(name="Country", default="pl", update=_init)  # type: ignore
    language: bpy.props.StringProperty(name="Language", default="pl", update=_init)  # type: ignore
    debug: bpy.props.BoolProperty(name="Debug", default=False, update=_init)  # type: ignore

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "country")
        layout.prop(self, "language")


class IkeaImportOperator(bpy.types.Operator):
    """
    Fetch a 3D model from IKEA and import it into the scene.
    """

    bl_idname = "ikea.import"
    bl_label = "Import a product"

    itemName: bpy.props.StringProperty()  # type: ignore
    itemNo: bpy.props.StringProperty()  # type: ignore

    def execute(self, context) -> t.Set[str]:
        if not bpy.app.online_access:
            self.report({"ERROR"}, "IKEA Browser requires online access")
            return {"CANCELLED"}

        try:
            _, imported_objects = _import_ikea_model(self.itemNo, self.itemName)
            _move_root_objects(imported_objects, bpy.context.scene.cursor.location)
        except IkeaException as e:
            self.report({"ERROR"}, str(e))
        return {"FINISHED"}


class IkeaCartImportOperator(bpy.types.Operator):
    """
    Import every product from a pasted IKEA cart/share link.
    """

    bl_idname = "ikea.import_cart"
    bl_label = "Import Cart"

    def execute(self, context) -> t.Set[str]:
        global last_attempted_cart_entries, last_successful_cart_entries, last_failed_cart_entries, last_failed_cart_link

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
        last_failed_cart_entries = []
        last_failed_cart_link = ""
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

        last_failed_cart_entries = _subtract_cart_entries(last_attempted_cart_entries, last_successful_cart_entries)

        if skipped:
            self.report({"WARNING"}, f"Imported {imported_count} products, skipped {len(skipped)}")
            for skipped_entry in skipped:
                log.warning("%s", skipped_entry)
        else:
            self.report({"INFO"}, f"Imported {imported_count} products")

        return {"FINISHED"}


class IkeaGenerateSceneCartLinkOperator(bpy.types.Operator):
    bl_idname = "ikea.generate_scene_cart_link"
    bl_label = "Generate Scene Cart Link"

    def execute(self, context) -> t.Set[str]:
        global last_scene_cart_entries, last_scene_cart_link

        last_scene_cart_entries = _collect_scene_ikea_models(context)
        if not last_scene_cart_entries:
            self.report({"ERROR"}, "No IKEA models found in the scene")
            return {"CANCELLED"}

        last_scene_cart_link = _format_cart_link(last_scene_cart_entries)
        context.window_manager.ikea_scene_cart_link = last_scene_cart_link
        context.window_manager.clipboard = last_scene_cart_link
        self.report({"INFO"}, f"Generated cart link for {len(last_scene_cart_entries)} IKEA items")
        return {"FINISHED"}


class IkeaSumScenePriceOperator(bpy.types.Operator):
    bl_idname = "ikea.sum_scene_price"
    bl_label = "Sum Scene Price"

    def execute(self, context) -> t.Set[str]:
        global last_scene_cart_entries, last_scene_total_price, last_scene_price_breakdown

        last_scene_cart_entries = _collect_scene_ikea_models(context)
        if not last_scene_cart_entries:
            self.report({"ERROR"}, "No IKEA models found in the scene")
            return {"CANCELLED"}

        price_breakdown = _scene_models_to_price_breakdown(context)
        last_scene_price_breakdown = _format_price_breakdown(price_breakdown)
        last_scene_total_price = last_scene_price_breakdown or "No price data found"
        context.window_manager.ikea_scene_total_price = last_scene_total_price
        self.report({"INFO"}, f"Scene price: {last_scene_total_price}")
        return {"FINISHED"}


class IkeaGenerateFailedCartLinkOperator(bpy.types.Operator):
    bl_idname = "ikea.generate_failed_cart_link"
    bl_label = "Generate Failed Cart Link"

    def execute(self, context) -> t.Set[str]:
        global last_failed_cart_entries, last_failed_cart_link

        if not last_failed_cart_entries:
            self.report({"ERROR"}, "No failed downloads to turn into a cart link")
            return {"CANCELLED"}

        failed_cart_link = _format_cart_link(last_failed_cart_entries)
        last_failed_cart_link = failed_cart_link
        context.window_manager.ikea_failed_cart_link = failed_cart_link
        context.window_manager.clipboard = failed_cart_link
        self.report({"INFO"}, f"Generated cart link for {len(last_failed_cart_entries)} failed items")
        return {"FINISHED"}


class IkeaBrowserPanel(bpy.types.Panel):
    """
    Browse IKEA products.

    For each product, add a button for the IkeaImportOperator.
    """

    bl_label = "IKEA Browser"
    bl_idname = "OBJECT_PT_ikea_browser"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "IKEA"

    def draw(self, context) -> None:
        if not bpy.app.online_access:
            self.layout.label(text="Blender is set to offline mode")
            self.layout.label(text="To use IKEA Browser, enable online access:")
            self.layout.operator("screen.userpref_show", text="Open Preferences").section = "SYSTEM"
            return

        layout = self.layout
        prefs = bpy.context.preferences.addons[__package__].preferences
        layout.label(text=f"Region: {prefs.country.upper()} - Language: {prefs.language.upper()}")
        layout.prop(context.window_manager, "ikea_search", text="", icon="VIEWZOOM")

        if not search_results and context.window_manager.ikea_search:
            layout.label(text="No products or 3D model found for: " + context.window_manager.ikea_search)
            return

        grid = layout.grid_flow(even_columns=True)
        for result in search_results:
            log.debug("Displaying product: %s", result)

            box = grid.box()
            box.label(text=result["mainImageAlt"])
            icon = _get_thumbnail_icon(result["itemNo"], result["mainImageUrl"])
            box.template_icon(icon_value=icon, scale=10)
            btn = box.operator(IkeaImportOperator.bl_idname, text="Import")
            btn.itemNo = result["itemNo"]
            btn.itemName = result["name"]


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


class IkeaCartSummaryPanel(bpy.types.Panel):
    bl_label = "IKEA Cart Tools"
    bl_idname = "OBJECT_PT_ikea_cart_tools"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "IKEA"

    def draw(self, context) -> None:
        layout = self.layout

        layout.label(text="Cart Link")
        layout.operator(IkeaGenerateSceneCartLinkOperator.bl_idname, text="Generate Cart Link")
        if last_scene_cart_link:
            open_scene_link = layout.operator("wm.url_open", text="Open Cart Link")
            open_scene_link.url = last_scene_cart_link

        layout.separator()
        layout.label(text="Price")
        layout.operator(IkeaSumScenePriceOperator.bl_idname, text="Sum Up Price")
        layout.label(text=last_scene_total_price or "No price summary yet")

        layout.separator()
        layout.label(text="Failed Cart Link")
        layout.operator(IkeaGenerateFailedCartLinkOperator.bl_idname, text="Generate Failed Cart Link")
        if last_failed_cart_link:
            open_failed_link = layout.operator("wm.url_open", text="Open Failed Cart Link")
            open_failed_link.url = last_failed_cart_link


_last_itemNo = None
_last_pip = None


class IkeaProductPanel(bpy.types.Panel):
    """
    If the currently selected object has an "ikeaItemNo" property, display
    some details about the product and a button to open the IKEA website.
    """

    bl_label = "IKEA Product"
    bl_idname = "OBJECT_PT_ikea_product"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "IKEA"

    @classmethod
    def poll(self, context):
        return context.object and context.object.get("ikeaItemNo")

    def draw(self, context) -> None:
        global _last_pip, _last_itemNo

        layout = self.layout
        itemNo = context.object.get("ikeaItemNo")

        row = layout.row()
        row.label(text="Item No")
        row.label(text=ikea.format_item_no(itemNo))

        if not bpy.app.online_access:
            layout.label(text="Enable online access to see more details")
            return

        if itemNo == _last_itemNo and _last_pip != None:
            pip = _last_pip
        else:
            pip = ikea.get_pip(itemNo)
            _last_itemNo = itemNo
            _last_pip = pip

        if pip:
            icon = _get_thumbnail_icon(itemNo, pip["mainImage"]["url"])
            layout.template_icon(icon_value=icon, scale=10)

            grid = layout.grid_flow(row_major=True, even_rows=False, columns=2)
            grid.label(text="Name")
            grid.label(text=pip["name"])
            grid.label(text="Price")
            grid.label(text=pip["price"])
            grid.label(text="Style")
            grid.label(text=pip["styleGroup"])
            grid.label(text="Type")
            grid.label(text=pip["typeName"])

            layout.operator("wm.url_open", text="Open Website").url = pip["pipUrl"]
        else:
            layout.label(text="Product info missing")


def _update_search(self, context) -> None:
    global search_results
    if bpy.app.online_access:
        search_results = ikea.search(self.ikea_search)
    else:
        search_results = []


def register() -> None:
    bpy.types.WindowManager.ikea_search = bpy.props.StringProperty(
        name="Search", default="", update=_update_search, options={"SKIP_SAVE"}
    )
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
    bpy.types.WindowManager.ikea_scene_cart_link = bpy.props.StringProperty(
        name="Scene Cart Link", default="", options={"SKIP_SAVE"}
    )
    bpy.types.WindowManager.ikea_scene_total_price = bpy.props.StringProperty(
        name="Scene Total Price", default="", options={"SKIP_SAVE"}
    )
    bpy.types.WindowManager.ikea_failed_cart_link = bpy.props.StringProperty(
        name="Failed Cart Link", default="", options={"SKIP_SAVE"}
    )
    bpy.utils.register_class(IkeaBrowserPreferences)
    bpy.utils.register_class(IkeaBrowserPanel)
    bpy.utils.register_class(IkeaCartImportPanel)
    bpy.utils.register_class(IkeaCartSummaryPanel)
    bpy.utils.register_class(IkeaProductPanel)
    bpy.utils.register_class(IkeaImportOperator)
    bpy.utils.register_class(IkeaCartImportOperator)
    bpy.utils.register_class(IkeaGenerateSceneCartLinkOperator)
    bpy.utils.register_class(IkeaSumScenePriceOperator)
    bpy.utils.register_class(IkeaGenerateFailedCartLinkOperator)

    _init(None, None)


def unregister() -> None:
    del bpy.types.WindowManager.ikea_search
    del bpy.types.WindowManager.ikea_cart_link
    del bpy.types.WindowManager.ikea_cart_include_instances
    del bpy.types.WindowManager.ikea_cart_place_origin
    del bpy.types.WindowManager.ikea_cart_offset_distance
    del bpy.types.WindowManager.ikea_scene_cart_link
    del bpy.types.WindowManager.ikea_scene_total_price
    del bpy.types.WindowManager.ikea_failed_cart_link
    bpy.utils.unregister_class(IkeaGenerateFailedCartLinkOperator)
    bpy.utils.unregister_class(IkeaSumScenePriceOperator)
    bpy.utils.unregister_class(IkeaGenerateSceneCartLinkOperator)
    bpy.utils.unregister_class(IkeaCartImportOperator)
    bpy.utils.unregister_class(IkeaImportOperator)
    bpy.utils.unregister_class(IkeaProductPanel)
    bpy.utils.unregister_class(IkeaCartSummaryPanel)
    bpy.utils.unregister_class(IkeaCartImportPanel)
    bpy.utils.unregister_class(IkeaBrowserPanel)
    bpy.utils.unregister_class(IkeaBrowserPreferences)
