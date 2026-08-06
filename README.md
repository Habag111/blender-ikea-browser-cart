# Blender IKEA Browser
Import 3D models from ikea.com into your scene!

![Screenshot](./.github/images/screenshot.jpg?raw=true)

Note that IKEA still owns the copyright for these models, you probably don't want to be using them commercially, I guess?

If you work at IKEA and can help me to make this more legit, please get in touch <3

This is very much an early proof-of-concept, check the github issues for an approximation of a roadmap

# Dev Notes
Blender 4.2.0 uses python 3.11 specifically, so use that to install bpy and create a virtualenv for if you want to have IDE autocompletions and such:
```
python3.11 -m venv venv
venv/bin/pip install bpy blender-stubs
```

## Manual Build
```
blender --command extension build
```

## Manual Installation
* blender -> edit -> preferences -> add-ons -> install from disk -> select the .zip file


# Configuration
* After installation, expand the addon settings in preferences
* Set your country code (e.g., 'ie' for Ireland, 'fr' for France)
* Set your language code (e.g., 'en' for English, 'fr' for French)
* The current region and language will be displayed in the IKEA Browser panel

# Bulk Cart Import
The addon now splits the sidebar into separate panels for single-item search/import, cart import, and cart tools.

Paste an IKEA share/cart link into the text box, choose whether to include instanced duplicates, and click `Import Cart`.

Unavailable products are skipped and reported, imported products are organized under a root `Ikea_cart` collection, and each product gets its own subcollection inside that root.

You can also choose to place all imported products at world origin, or space them apart by a configurable offset distance.

When duplicate mode is enabled, the addon creates linked copies inside each product collection instead of offset control empties.

After the cart is imported, you can optionally apply an IKEA configurator JSON file with the `Apply Configurator JSON` button in the cart panel. The file picker accepts the format described in `details.md`, and the addon matches entries to imported objects by `ikeaItemNo`.

If the JSON contains more entries than the scene, or the scene contains more imported objects than the JSON, the extras are ignored.

The cart tools panel also includes scene-level tools:

* Generate a cart link from all IKEA models currently in the scene.
* Open the generated cart link with a button.
* Sum the total price for all IKEA models currently in the scene, grouped by locale/currency.
* Generate a cart link for items that failed to download, so you can search for alternatives.
* Open the failed-items cart link with a button.
