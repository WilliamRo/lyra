"""Translate between ACP model IDs and Lyra model/effort choices."""
import re


EFFORTS = ("Off", "Default", "On", "Minimal", "Low", "Medium", "High", "XHigh", "Max")
_FLATTENED_EFFORTS = ("Off", "Minimal", "Low", "Medium", "High", "XHigh", "Max")
_EFFORT_NAMES = {
    **{effort.lower(): effort for effort in EFFORTS},
    "none": "Off",
    "thinking off": "Off",
    "thinking on": "On",
}
_FLATTENED_EFFORT_NAMES = {
    **{effort.lower(): effort for effort in _FLATTENED_EFFORTS},
    "none": "Off",
}
_VARIANT = re.compile(r"(.+?)\s+\(([^()]+)\)")


def _canonical_effort(value):
    if not isinstance(value, str):
        return None
    return _EFFORT_NAMES.get(value.strip().lower())


def _fallback_effort(variants):
    """Pick the first non-Off effort when falling back on a model-only switch."""
    return (next((item for item in EFFORTS if item != "Off" and item in variants), None)
            or next((item for item in EFFORTS if item in variants), None))


def _flatten_select_options(raw_options):
    if not isinstance(raw_options, list):
        return []
    flat = []
    for option in raw_options:
        if (isinstance(option, dict) and "value" not in option and "id" not in option
                and isinstance(option.get("options"), list)):
            flat.extend(option["options"])
        else:
            flat.append(option)
    return flat


def _entry_names(entries):
    names = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw = entry.get("modelId")
        if not isinstance(raw, str) or not raw.strip() or raw in names:
            continue
        name = entry.get("name")
        name = name.strip() if isinstance(name, str) and name.strip() else raw
        match = _VARIANT.fullmatch(name)
        effort = _FLATTENED_EFFORT_NAMES.get(match[2].lower()) if match else None
        names[raw] = (match[1] if effort else name, effort)
    return names


def _select_option(config_options, category):
    if not isinstance(config_options, list):
        return None
    for option in config_options:
        if isinstance(option, dict) and option.get("type") == "select" and option.get("category") == category:
            return option
    return None


def _use_config_options(names, config_options):
    # Live agy emits flattened "<base> (<effort>)" names and configOptions
    # together. Those catalogs stay on set_model. Structured mode is only for
    # agents with no flattened names and a model select, such as grok.
    if not isinstance(config_options, list) or not config_options:
        return False
    if any(effort is not None for _base, effort in names.values()):
        return False
    return _select_option(config_options, "model") is not None


def _effort_groups(names):
    groups = {}
    for _raw, (base, effort) in names.items():
        if effort is None:
            continue
        groups.setdefault(base, set()).add(effort)
    return groups


def _config_id(option):
    if not isinstance(option, dict):
        return None
    ident = option.get("id")
    return ident if isinstance(ident, str) and ident else None


def _effort_wire(option, known_wires=None):
    """Return (canonical effort, wire string). Prefer value, then id, then name."""
    if isinstance(option, str):
        token = option.strip()
        if not token:
            return None
        if known_wires and token.lower() in known_wires:
            return known_wires[token.lower()][0], token
        canon = _canonical_effort(token)
        return (canon, token) if canon else None
    if not isinstance(option, dict):
        return None
    wire = None
    for key in ("value", "id", "name"):
        raw = option.get(key)
        if isinstance(raw, str) and raw.strip():
            wire = raw.strip()
            break
    if wire is None:
        return None
    name_canon = _canonical_effort(option.get("name"))
    if name_canon is None and known_wires and wire.lower() in known_wires:
        return known_wires[wire.lower()][0], wire
    for key in ("value", "id", "name"):
        canon = _canonical_effort(option.get(key))
        if canon:
            # Hybrid toggle-only providers (e.g. qwen-code qwen-chat-template) pair
            # value="default" with name="Thinking on" alongside value="none" ("Thinking off").
            if canon == "Default" and name_canon == "On":
                return "On", wire
            return canon, wire
    return None


def _wires_in_effort_order(raw_options, known_wires=None):
    wires = {}
    for option in _flatten_select_options(raw_options):
        parsed = _effort_wire(option, known_wires=known_wires)
        if parsed is None:
            continue
        canon, wire = parsed
        wires.setdefault(canon, wire)
    return [(effort, wires[effort]) for effort in EFFORTS if effort in wires]


def _model_from_option(option):
    if isinstance(option, str) and option.strip():
        token = option.strip()
        return token, token
    if not isinstance(option, dict):
        return None
    raw = option.get("value", option.get("id"))
    if not isinstance(raw, str) or not raw.strip():
        return None
    raw = raw.strip()
    name = option.get("name")
    label = name.strip() if isinstance(name, str) and name.strip() else raw
    return raw, label


def _current_value(option):
    if not isinstance(option, dict):
        return None
    value = option.get("currentValue")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


class ModelChoices:
    def __init__(self, entries, config_options=None, *, observed_efforts=None):
        self.by_raw = {}
        self.variants = {}
        self.labels = {}
        self._wire = {}
        self.model_config_id = None
        self.effort_config_id = None
        self.static_efforts = set()
        self.observed_efforts = {
            model_id: list(pairs) for model_id, pairs in (observed_efforts or {}).items()
            if isinstance(model_id, str) and isinstance(pairs, (list, tuple))
        }
        self.config_options = config_options if isinstance(config_options, list) else None
        if not isinstance(entries, list):
            entries = list(entries)
        names = _entry_names(entries)
        if _use_config_options(names, self.config_options):
            self.mode = "config_options"
            self._init_config_options(entries, names, self.config_options)
        else:
            self.mode = "set_model"
            self._init_set_model(names)

    def _init_set_model(self, names):
        grouped = {name for name, effort in names.values() if effort is not None}
        logical_ids = {raw: name if name in grouped else raw for raw, (name, _) in names.items()}
        reserved = set(logical_ids.values())
        # A group owns its base name. Allocate aliases for displaced standalone
        # IDs only after reserving every other model's ID, regardless of order.
        for raw in sorted(grouped.intersection(names)):
            name, _ = names[raw]
            if name in grouped:
                continue
            alias = name
            number = 2
            while alias in reserved:
                suffix = f"#{number}"
                alias = raw[:128 - len(suffix)] + suffix
                number += 1
            logical_ids[raw] = alias
            reserved.add(alias)

        for raw, (name, effort) in names.items():
            model = logical_ids[raw]
            self.labels.setdefault(model, name)
            self.by_raw[raw] = (model, effort)
            self.variants.setdefault(model, {}).setdefault(effort, raw)

    def _init_config_options(self, entries, names, config_options):
        model_opt = _select_option(config_options, "model")
        effort_opt = _select_option(config_options, "thought_level")
        self.model_config_id = _config_id(model_opt)
        self.effort_config_id = _config_id(effort_opt)
        global_efforts = _wires_in_effort_order(None if effort_opt is None else effort_opt.get("options"))
        global_wire = {canon: wire for canon, wire in global_efforts}
        global_by_wire = {wire.lower(): (canon, wire) for canon, wire in global_efforts}
        groups = _effort_groups(names)
        models = []
        seen = set()
        option_rows = _flatten_select_options(None if model_opt is None else model_opt.get("options"))
        if option_rows:
            for option in option_rows:
                parsed = _model_from_option(option)
                if parsed is None or parsed[0] in seen:
                    continue
                seen.add(parsed[0])
                models.append(parsed)
        else:
            for raw, (name, _effort) in names.items():
                models.append((raw, name))

        by_id = {}
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict) and isinstance(entry.get("modelId"), str):
                    by_id.setdefault(entry["modelId"], entry)

        current_model = _current_value(model_opt)
        for model_id, label in models:
            entry = by_id.get(model_id)
            meta = entry.get("_meta") if isinstance(entry, dict) else None
            restricted = meta.get("reasoningEfforts") if isinstance(meta, dict) else None
            if isinstance(restricted, list):
                efforts = _wires_in_effort_order(restricted, known_wires=global_by_wire)
                self.static_efforts.add(model_id)
            elif groups:
                # A flattened catalog owns the effort table. An option name that
                # is not a "<base> (<effort>)" group, such as Orchestrator (Neon),
                # keeps an empty list instead of the global thought_level options.
                found = groups.get(label, ())
                efforts = [(canon, global_wire.get(canon, canon.lower()))
                           for canon in EFFORTS if canon in found]
                self.static_efforts.add(model_id)
            elif model_id == current_model:
                efforts = global_efforts
                self.observed_efforts[model_id] = list(global_efforts)
            elif model_id in self.observed_efforts:
                efforts = self.observed_efforts[model_id]
            else:
                efforts = global_efforts
            self.labels.setdefault(model_id, label)
            variants = self.variants.setdefault(model_id, {})
            self.by_raw.setdefault(model_id, (model_id, None))
            for canon, wire in efforts:
                variants.setdefault(canon, wire)
                self._wire.setdefault((model_id, canon), wire)

    def _active_options(self, config_options):
        options = self.config_options if config_options is None else config_options
        if not isinstance(options, list):
            options = []
        return _select_option(options, "model"), _select_option(options, "thought_level")

    def _canon_for(self, model_id, wire):
        if not isinstance(wire, str):
            return None
        token = wire.strip().lower()
        for canon, stored in self.variants.get(model_id, {}).items():
            if isinstance(stored, str) and stored.strip().lower() == token:
                return canon
        canon = _EFFORT_NAMES.get(token)
        if canon in self.variants.get(model_id, {}):
            return canon
        return None

    def _requested_canon(self, model_id, effort):
        """Validate an operator-requested effort label against model_id's canonical labels only.
        Never alias across distinct canonical labels that share a provider wire value (e.g.
        binary models mapping canonical 'On' to wire 'default' must reject explicit 'Default')."""
        if not isinstance(effort, str):
            return None
        variants = self.variants.get(model_id, {})
        if effort in variants:
            return effort
        token = effort.strip().lower()
        for canon in variants:
            if isinstance(canon, str) and canon.lower() == token:
                return canon
        canon = _EFFORT_NAMES.get(token)
        if canon in variants:
            return canon
        return None

    def selection(self, raw, config_options=None):
        if self.mode != "config_options":
            return self.by_raw.get(raw, (raw, None))
        model_opt, effort_opt = self._active_options(config_options)
        current_model = _current_value(model_opt)
        if current_model in self.variants:
            model_id = current_model
        elif isinstance(raw, str) and raw in self.variants:
            model_id = raw
        else:
            return (raw, None)
        return model_id, self._canon_for(model_id, _current_value(effort_opt))

    def confirms_absence(self, catalog, config_options, model, effort):
        """Only a complete model (and, when needed, effort) list establishes removal."""
        if (catalog.get("partial") or catalog.get("hasMore") or catalog.get("nextCursor")
                or catalog.get("complete") is False or catalog.get("isComplete") is False):
            return False
        current = catalog.get("currentModelId")
        if self.mode == "set_model":
            entries = catalog.get("availableModels")
            return (isinstance(entries, list) and bool(entries) and current in self.by_raw
                    and len(entries) == len(self.by_raw))
        model_opt, effort_opt = self._active_options(config_options)
        rows = _flatten_select_options((model_opt or {}).get("options"))
        if not rows or not all(_model_from_option(row) for row in rows):
            return False
        if self.selection(current, config_options)[0] not in self.variants:
            return False
        if model not in self.variants or effort is None:
            return True
        global_efforts = _wires_in_effort_order((effort_opt or {}).get("options"))
        known_wires = {wire.lower(): (canon, wire) for canon, wire in global_efforts}
        for entry in catalog.get("availableModels") or []:
            if isinstance(entry, dict) and entry.get("modelId") == model:
                meta = entry.get("_meta")
                if isinstance(meta, dict) and isinstance(meta.get("reasoningEfforts"), list):
                    return all(_effort_wire(row, known_wires=known_wires)
                               for row in _flatten_select_options(meta["reasoningEfforts"]))
        efforts = _flatten_select_options((effort_opt or {}).get("options"))
        return bool(efforts) and all(_effort_wire(row) for row in efforts)

    def catalog(self, current, config_options=None):
        active_model, active_effort = self.selection(current, config_options)
        return [{"id": model, "label": self.labels[model],
                 "efforts": [effort for effort in EFFORTS if effort in variants],
                 "default_effort": active_effort if model == active_model else None}
                for model, variants in self.variants.items()]

    def target_id(self, raw_model, config_options=None):
        if self.mode != "config_options":
            return raw_model
        model_id, canon = self.selection(raw_model, config_options)
        if model_id not in self.variants:
            return raw_model
        wire = self._wire.get((model_id, canon))
        if canon is None or not wire:
            return model_id
        return f"{model_id}:{wire}"

    def resolve(self, model, effort, current):
        if self.mode == "config_options":
            found = self.resolve_steps(model, effort, current)
            return None if found is None else found[0]
        return self._resolve_set_model(model, effort, current)

    def resolve_steps(self, model, effort, raw_model, config_options=None):
        if model is None and effort is None:
            return None
        if self.mode != "config_options":
            wire = self._resolve_set_model(model, effort, raw_model)
            if wire is None:
                return None
            return wire, [], self.selection(wire)
        return self._resolve_config_steps(model, effort, raw_model, config_options)

    def _resolve_set_model(self, model, effort, current):
        if model is None and effort is None:
            return None
        active_model, active_effort = self.selection(current)
        if model is None:
            model = active_model
        variants = self.variants.get(model, {})
        if effort is None:
            # Model-only requests preserve a supported effort, then prefer a bare model.
            if active_effort in variants:
                effort = active_effort
            elif None not in variants:
                effort = _fallback_effort(variants)
        if current in self.by_raw and (model, effort) == (active_model, active_effort):
            return current
        return variants.get(effort)

    def _resolve_config_steps(self, model, effort, raw_model, config_options):
        active_model, active_effort = self.selection(raw_model, config_options)
        if model is None:
            model = active_model
        variants = self.variants.get(model, {})
        if model not in self.variants:
            return None
        if effort is None:
            if active_effort in variants:
                effort = active_effort
            elif None not in variants:
                effort = _fallback_effort(variants)
        else:
            effort = self._requested_canon(model, effort)
            if effort not in variants:
                return None
        if effort is not None and effort not in variants:
            return None
        wire = self._wire.get((model, effort)) if effort is not None else None
        target = model if effort is None or not wire else f"{model}:{wire}"
        steps = []
        if model != active_model and self.model_config_id:
            steps.append((self.model_config_id, model))
        if (wire and self.effort_config_id and
                (model != active_model or effort != active_effort)):
            steps.append((self.effort_config_id, wire))
        return target, steps, (model, effort)
