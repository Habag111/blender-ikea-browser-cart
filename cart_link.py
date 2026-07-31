import typing as t
import logging
import re

import bpy

from .ikea_lib import IkeaException
from . import get_ikea_api

log = logging.getLogger(__name__)

IKEA_CART_URL_PREFIX = "https://www.ikea.com/{country}/{language}/favourites/receive-share/"
LOCALE_CURRENCY_MAP = {
    # "ie": "EUR",
    "pl": "PLN",
    "ie": "EUR",
}

CartEntry = t.Tuple[str, int]

last_scene_cart_entries: t.List[CartEntry] = []
last_scene_cart_link = ""
last_scene_total_price = ""
last_scene_price_breakdown = ""
last_failed_cart_entries: t.List[CartEntry] = []
last_failed_cart_link = ""


def _locale_currency_code(country: str) -> str:
    return LOCALE_CURRENCY_MAP.get(country.lower(), country.upper())


def _format_cart_link(entries: t.Iterable[CartEntry]) -> str:
    counts: t.Dict[str, int] = {}
    for itemNo, quantity in entries:
        if quantity > 0:
            counts[itemNo] = counts.get(itemNo, 0) + quantity

    item_parts = [f"{itemNo}:{quantity}" for itemNo, quantity in sorted(counts.items())]
    payload = ",".join(item_parts)
    ikea = get_ikea_api()
    return IKEA_CART_URL_PREFIX.format(country=ikea.country, language=ikea.language) + payload + "?source=cart"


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
    ikea = get_ikea_api()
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


classes = (
    IkeaGenerateSceneCartLinkOperator,
    IkeaSumScenePriceOperator,
    IkeaGenerateFailedCartLinkOperator,
    IkeaCartSummaryPanel,
)


def register() -> None:
    bpy.types.WindowManager.ikea_scene_cart_link = bpy.props.StringProperty(
        name="Scene Cart Link", default="", options={"SKIP_SAVE"}
    )
    bpy.types.WindowManager.ikea_scene_total_price = bpy.props.StringProperty(
        name="Scene Total Price", default="", options={"SKIP_SAVE"}
    )
    bpy.types.WindowManager.ikea_failed_cart_link = bpy.props.StringProperty(
        name="Failed Cart Link", default="", options={"SKIP_SAVE"}
    )
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister() -> None:
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
    del bpy.types.WindowManager.ikea_scene_cart_link
    del bpy.types.WindowManager.ikea_scene_total_price
    del bpy.types.WindowManager.ikea_failed_cart_link
