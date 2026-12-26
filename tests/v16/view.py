"""Choose transient preview settings for the local demonstration process only."""
import bpy

ctx = bpy.context
sc = ctx.scene
pref = ctx.preferences.addons['cycles'].preferences
pref.compute_device_type = 'CUDA'
pref.get_devices()
for device in pref.devices:
    device.use = device.type=='CUDA'
sc.cycles.device = 'GPU' if any(d.use for d in pref.devices) else 'CPU'
sc.cycles.preview_samples = 12
sc.cycles.use_preview_denoising = True
sc.cycles.preview_denoiser = 'OPENIMAGEDENOISE'
for area in ctx.screen.areas:
    if area.type=='VIEW_3D':
        space = area.spaces.active
        space.region_3d.view_perspective = 'CAMERA'
        space.overlay.show_overlays = False
        space.shading.type = 'RENDERED'
