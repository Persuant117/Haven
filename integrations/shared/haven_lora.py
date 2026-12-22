"""Shared, local Haven LoRA configuration and graph helpers."""
import json
import math
from pathlib import Path

REGISTRY = Path(r'C:\HavenExample\Haven-v2\build\helpers\lora_registry.json')
LORA_ROOTS = (
    Path(r'C:\HavenExample\FastModels\loras'),
    Path(r'C:\HavenExample\Storage\Models\ComfyUI\loras'),
)


def read_registry():
    data = json.loads(REGISTRY.read_text(encoding='utf-8-sig'))
    entries = data['loras']
    if not isinstance(entries, list):
        raise ValueError('Registry loras must be a list.')
    lookup = {}
    for entry in entries:
        name, filename = entry['name'], entry['filename']
        if not isinstance(name, str) or not name.strip() or not isinstance(filename, str) or not filename.strip():
            raise ValueError('Each LoRA needs a name and filename.')
        if not isinstance(entry['workflows'], list) or not all(isinstance(x, str) for x in entry['workflows']):
            raise ValueError(f'Invalid workflows for {name}.')
        for key in {name.casefold(), filename.casefold()}:
            if key in lookup:
                raise ValueError(f'Duplicate LoRA name or filename: {key}')
            lookup[key] = entry
        strength(entry.get('default_strength', 1.0))
    return entries, lookup


def strength(value):
    n = float(value)
    if not math.isfinite(n) or not -100 <= n <= 100:
        raise ValueError('LoRA strength must be finite and within the native loader range -100 to 100.')
    return n


def valve_options(workflow):
    entries, _ = read_registry()
    return [
        {'value': e['filename'], 'label': e['name']}
        for e in entries if workflow in e['workflows']
    ]


def resolve(workflow, defaults, enable_defaults, mode, selections, default_selection=None):
    if mode not in ('default', 'none', 'only'):
        raise ValueError('lora_mode must be default, none, or only.')
    if mode == 'none' and selections:
        raise ValueError('lora_mode none cannot include LoRA selections.')
    _, lookup = read_registry()
    chosen = {}

    def add(spec):
        if not isinstance(spec, str):
            raise ValueError('LoRA selections must be strings: name or name=strength.')
        name, sep, value = spec.strip().partition('=')
        entry = lookup.get(name.strip().casefold())
        if entry is None:
            raise ValueError(f'Unregistered LoRA: {name}. Use list_loras or update the registry.')
        if workflow not in entry['workflows']:
            raise ValueError(f'{name} is not registered for {workflow}.')
        filename = entry['filename']
        valid = False
        for base in LORA_ROOTS:
            root = base.resolve()
            path = (root / filename).resolve()
            if path.is_relative_to(root) and path.is_file():
                valid = True
                break
        if not valid:
            raise ValueError(f'LoRA file missing or outside the LoRA folder: {filename}')
        n = strength(value.strip() if sep else chosen.get(filename.casefold(), {}).get('strength', entry.get('default_strength', 1.0)))
        chosen[filename.casefold()] = {'name': entry['name'], 'filename': filename, 'strength': n}

    if mode == 'default' and enable_defaults:
        lines = [line.strip() for line in defaults.replace(';', '\n').splitlines() if line.strip()]
        if default_selection is None:
            # Backward compatible with the earlier text-only tools.
            for line in lines:
                add(line)
        elif default_selection:
            for name in default_selection:
                add(name)
            # This text field only adjusts selected defaults, never activates others.
            for line in lines:
                name, sep, value = line.partition('=')
                entry = lookup.get(name.strip().casefold())
                if entry is None:
                    raise ValueError(f'Unregistered LoRA in strength overrides: {name}')
                if entry['filename'].casefold() in chosen and sep:
                    add(line)
    if mode != 'none':
        for spec in selections or []:
            add(spec)
    return list(chosen.values())


async def validate_loader(session, selected):
    """Compatibility hook for installed tools; validation is deferred to execution.

    resolve() checks registered files locally. The managed ComfyUI REST
    execution endpoint validates the submitted loader nodes after the backend
    is available. Do not connect to a transient backend port before execution.
    """
    return None


def new_node_id(graph):
    return str(max((int(k) for k in graph if k.isdecimal()), default=0) + 1)


def inject(graph, selected, loader, sampler):
    if not selected:
        return
    expected = [loader, 0]
    if graph[loader]['class_type'] != 'UNETLoader' or graph[sampler]['class_type'] != 'KSampler' or graph[sampler]['inputs']['model'] != expected:
        raise ValueError('H3 model wiring changed; inspect the workflow before adding LoRAs.')
    previous = expected
    for entry in selected:
        node = new_node_id(graph)
        graph[node] = {
            'class_type': 'LoraLoaderModelOnly',
            'inputs': {'model': previous, 'lora_name': entry['filename'], 'strength_model': entry['strength']},
            '_meta': {'title': 'Haven LoRA: ' + entry['name']},
        }
        previous = [node, 0]
    graph[sampler]['inputs']['model'] = previous


def restore_dimensions(graph):
    # Keep the existing H3 alignment node, but bypass megapixel scaling.
    # Obtain exact dimensions from ComfyUI's decoded primary reference.
    graph['48']['inputs']['input'] = ['45', 0]
    size_node = new_node_id(graph)
    graph[size_node] = {
        'class_type': 'GetImageSize',
        'inputs': {'image': ['45', 0]},
        '_meta': {'title': 'Original reference dimensions'},
    }
    resize_node = new_node_id(graph)
    graph[resize_node] = {
        'class_type': 'ImageScale',
        'inputs': {'image': graph['9']['inputs']['images'], 'upscale_method': 'lanczos',
                   'width': [size_node, 0], 'height': [size_node, 1], 'crop': 'disabled'},
        '_meta': {'title': 'Restore original dimensions'},
    }
    graph['9']['inputs']['images'] = [resize_node, 0]


def positive_mp(value):
    if not math.isfinite(value) or value <= 0:
        raise ValueError('Megapixels must be a finite positive number.')
    return value
