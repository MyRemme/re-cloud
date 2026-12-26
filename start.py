"""Enable the local plug-in for this Blender process only."""
import sys, bpy
from pathlib import Path
here=Path(__file__).resolve().parent
local_pkg=(here/'aurelia_clouds').resolve()
mod=sys.modules.get('aurelia_clouds')
same=bool(mod and getattr(mod,'__file__',None) and Path(mod.__file__).resolve().parent==local_pkg)
if not same:
    if hasattr(bpy.types.Object,'ac_cloud'):
        for k,m in list(sys.modules.items()):
            if (k=='aurelia_clouds' or k.endswith('.aurelia_clouds')) and hasattr(m,'unregister'):
                try:m.unregister()
                except Exception:pass
    for k in [name for name in sys.modules if name=='aurelia_clouds' or name.startswith('aurelia_clouds.')]:
        del sys.modules[k]
    if str(here) in sys.path:sys.path.remove(str(here))
    sys.path.insert(0,str(here))
    import aurelia_clouds
    if not hasattr(bpy.types.Object,'ac_cloud'):
        aurelia_clouds.register()
elif not hasattr(bpy.types.Object,'ac_cloud'):
    mod.register()
def sidebar():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type!='VIEW_3D':continue
            area.spaces.active.show_region_ui=True
            region=next((r for r in area.regions if r.type=='UI'),None)
            if region and hasattr(region,'active_panel_category'):
                try:region.active_panel_category='re-cloud'
                except (ValueError,TypeError,RuntimeError):pass
    return None
if not bpy.app.background:bpy.app.timers.register(sidebar,first_interval=.65)
