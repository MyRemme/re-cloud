import bpy
from . import geometry, atmosphere
from .engine import PROFILES

LIGHT_MODES = ('BAKED', 'HYBRID', 'PHYSICAL')

PALETTES = {
    'high': '637FA8 938FB8 C0A5BE F6BCA5 FFC484 FFCD7F FFF0B5',
    'distant': '567799 8095B6 A7ABC6 D7B6BC FCBB98 FFD392 FFF0C5',
    'rose': '736F99 A588A9 D19EB3 FFB29C FFC283 FFD486 FFF0B6',
    'gold': '59769C 928BAF C99FB3 F7B398 FFB96B FFCA65 FFF0A9',
    'dawn': '846B96 AB84A8 D69BB2 FFAB91 FFB46F FFC973 FFEAB0',
    'leeward': '526F96 748DB0 949DC2 BCA9BF EFB39F FFCC93 FFE4AB',
    'day': '466588 758EAF B7C9E2 DCE6F3 E7EFFA F8F9FF FFFDF6',
    'storm': '2C384A 425268 5C6E86 7C8FA6 A2B3C6 C9D6E4 E8F0F8',
    'dream': '7D72A6 A58BC0 CF9FC7 F2B5CB FFC8BE FFDEC9 FFF3EA',
}

_DEFAULT_GAIN = (.56, .60, .67, .79, 1.27, 2.18, 3.48)
_PALETTE_GAINS = {
    'leeward': (.52, .54, .56, .62, .76, 1.01, 1.46),
    'storm': (.38, .44, .52, .64, .92, 1.42, 2.15),
    'dream': (.58, .66, .78, .96, 1.32, 1.92, 2.75),
}


def linear(h, k):
    rgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    return tuple((x / 12.92 if x < .04045 else ((x + .055) / 1.055) ** 2.4) * k for x in rgb) + (1.,)


def _resolve_palette(p):
    palette = getattr(p, 'palette', 'AUTO')
    if palette == 'AUTO':
        if getattr(p, 'outline', None):
            palette = 'gold'
        else:
            m = PROFILES.get(getattr(p, 'profile', ''))
            if m is None:
                palette = 'gold'
            else:
                palette = 'leeward' if m['root'] in ('Aurora', 'Gulf', 'Shoal') else m['palette']
    return palette if palette in PALETTES else 'gold'


def _scatter_albedo(palette, p_gain=1.0):
    stops = PALETTES[palette].split()
    c4 = linear(stops[4], 1.0)
    c5 = linear(stops[5], 1.0)
    avg = [(c4[i] + c5[i]) * 0.5 for i in range(3)]
    peak = max(max(avg), 1e-4)
    norm = [c / peak for c in avg]
    if palette == 'storm':
        tint, base = 0.42, 0.80
    elif palette == 'leeward':
        tint, base = 0.34, 0.88
    elif palette == 'dream':
        tint, base = 0.38, 0.95
    else:
        tint, base = 0.32, 0.95
    gain_mod = max(0.45, min(1.06, 0.70 + 0.30 * max(0.05, float(p_gain))))
    return tuple(
        max(0.05, min(0.985, (1.0 - tint + tint * ch) * base * gain_mod))
        for ch in norm
    ) + (1.0,)


def _set_input(node, key, value):
    sock = node.inputs.get(key)
    if sock is not None:
        sock.default_value = value


def paint(mat, p):
    if not mat or not mat.node_tree:
        return
    # Reject ambiguous effect nodes before touching the artist's ramp or mode.
    atmosphere.paint(mat, p)
    nodes = mat.node_tree.nodes
    palette = _resolve_palette(p)
    p_gain = float(getattr(p, 'gain', 1.0))

    ramp_node = nodes.get('AC Color')
    if ramp_node is not None:
        gains = _PALETTE_GAINS.get(palette, _DEFAULT_GAIN)
        ramp = ramp_node.color_ramp
        for e, h, g in zip(ramp.elements, PALETTES[palette].split(), gains):
            e.color = linear(h, g * p_gain)

    mode = getattr(p, 'light_mode', 'BAKED')
    if mode not in LIGHT_MODES:
        mode = 'BAKED'
    anisotropy = max(-0.95, min(0.95, float(getattr(p, 'anisotropy', 0.45))))
    hybrid_mix = max(0.0, min(1.0, float(getattr(p, 'hybrid_mix', 0.55))))

    if mode == 'BAKED':
        phys_weight = 0.0
    elif mode == 'PHYSICAL':
        phys_weight = 1.0
    else:
        phys_weight = 1.0 - hybrid_mix

    princ = nodes.get('AC Principled')
    if princ is not None:
        _set_input(princ, 'Color', _scatter_albedo(palette, p_gain))
        _set_input(princ, 'Anisotropy', anisotropy)
        _set_input(princ, 'Emission Strength', 0.0)
        _set_input(princ, 'Blackbody Intensity', 0.0)
        _set_input(princ, 'Density Attribute', '')
        _set_input(princ, 'Color Attribute', '')
        _set_input(princ, 'Temperature Attribute', '')

    mix = nodes.get('AC ModeMix')
    if mix is not None:
        mix.inputs[0].default_value = phys_weight
    # A full paint (also after a bake) consumes any deferred AUTO change.
    if getattr(p, 'held_palette', ''):
        p.property_unset('held_palette')


def refresh(mat, p):
    # Do not repaint the original ramp or physical branch during purely
    # atmospheric edits. An artist may have customized these by hand.
    from . import base_paint_signature
    if ((atmosphere.signature(p) or mat.get(atmosphere.MARKER))
            and p.painted.partition('|')[0] == base_paint_signature(p)):
        atmosphere.paint(mat, p)
    else:
        paint(mat, p)


def make(p):
    mat = bpy.data.materials.new('re-cloud · ' + geometry.title(p))
    if mat.node_tree is None:
        mat.use_nodes = True
    mat.cycles.emission_sampling = 'NONE'
    tree = mat.node_tree
    tree.nodes.clear()

    def node(t, x, y, label, name=None):
        n = tree.nodes.new('ShaderNode' + t)
        n.location = (x, y)
        n.label = label
        if name:
            n.name = name
        return n

    def wire(a, b):
        tree.links.new(a, b)

    sun = node('Attribute', -860, 360, '烘焙明暗', 'AC Sunlight')
    sun.attribute_name = 'sunlight'
    den = node('Attribute', -860, 40, '云体密度', 'AC Density')
    den.attribute_name = 'density'

    ramp = node('ValToRGB', -560, 360, '晨光色带', 'AC Color')
    ramp.width = 250
    r = ramp.color_ramp
    r.interpolation = 'LINEAR'
    r.elements[1].position = .931
    for pos in (.18, .342, .514, .693, .808):
        r.elements.new(pos)
    wire(sun.outputs['Fac'], ramp.inputs[0])

    em = node('Emission', -200, 360, '云内散射近似', 'AC BakedEm')
    wire(ramp.outputs[0], em.inputs[0])
    wire(den.outputs['Fac'], em.inputs[1])

    ab = node('VolumeAbsorption', -200, 140, '体积消光', 'AC BakedAbs')
    ab.inputs[0].default_value = (0.0, 0.0, 0.0, 1.0)
    wire(den.outputs['Fac'], ab.inputs[1])

    baked = node('AddShader', 40, 260, '烘焙体积合成', 'AC BakedAdd')
    wire(em.outputs[0], baked.inputs[0])
    wire(ab.outputs[0], baked.inputs[1])

    princ = node('VolumePrincipled', -200, -140, '物理体积散射', 'AC Principled')
    _set_input(princ, 'Density Attribute', '')
    _set_input(princ, 'Color Attribute', '')
    _set_input(princ, 'Temperature Attribute', '')
    _set_input(princ, 'Emission Strength', 0.0)
    _set_input(princ, 'Blackbody Intensity', 0.0)
    wire(den.outputs['Fac'], princ.inputs['Density'])

    mix = node('MixShader', 280, 160, '光照模式混合', 'AC ModeMix')
    mix.inputs[0].default_value = 0.0
    wire(baked.outputs[0], mix.inputs[1])
    wire(princ.outputs[0], mix.inputs[2])

    out = node('OutputMaterial', 500, 160, '云体', 'AC Output')
    wire(mix.outputs[0], out.inputs['Volume'])

    paint(mat, p)
    return mat
