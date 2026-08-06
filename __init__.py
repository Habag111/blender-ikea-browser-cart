import typing as t
import pathlib
import logging

import bpy
import bpy.utils.previews  # type: ignore

from .ikea_lib import IkeaApiWrapper, IkeaException


log = logging.getLogger(__name__)
thumbs = bpy.utils.previews.new()
ikea = IkeaApiWrapper("pl", "pl")
search_results = []


def get_ikea_api() -> IkeaApiWrapper:
    return ikea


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


from . import cart_import
from . import cart_link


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
            itemName, imported_objects = _import_ikea_model(self.itemNo, self.itemName)
            cart_import._tag_model_instance(imported_objects, f"{self.itemNo}:{imported_objects[0].as_pointer()}")
            cart_import._move_root_objects(imported_objects, bpy.context.scene.cursor.location)
            root_collection = cart_import._get_or_create_collection(cart_import.ROOT_CART_COLLECTION_NAME)
            cart_import._create_product_collection(root_collection, self.itemNo, itemName, imported_objects)
        except IkeaException as e:
            self.report({"ERROR"}, str(e))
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


classes = (
    IkeaBrowserPreferences,
    IkeaBrowserPanel,
    IkeaProductPanel,
    IkeaImportOperator,
)


def register() -> None:
    bpy.types.WindowManager.ikea_search = bpy.props.StringProperty(
        name="Search", default="", update=_update_search, options={"SKIP_SAVE"}
    )
    for cls in classes:
        bpy.utils.register_class(cls)

    cart_import.register()
    cart_link.register()

    _init(None, None)


def unregister() -> None:
    cart_link.unregister()
    cart_import.unregister()

    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)

    del bpy.types.WindowManager.ikea_search

