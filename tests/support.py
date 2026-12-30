"""Small HA boundary doubles; integration code and voluptuous run unchanged.

These tests run on Windows without a Home Assistant installation. Framework
entry/update calls mirror the signatures of the oldest supported release, named
in hacs.json (not newer-only helpers).
They test our flow decisions, not the Home Assistant frontend or registries.
"""

import importlib
import importlib.util
import json
import sys
from functools import cache
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import voluptuous as vol

INTEGRATION = Path(__file__).resolve().parents[1] / "custom_components" / "shevlogger"


def translation(language):
    path = INTEGRATION / "translations" / f"{language}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def cached_translations(hass, language, category, integration):
    """Texts by their flat name; Home Assistant puts English where one is missing."""
    texts = dict(translation("en")[category])
    if (INTEGRATION / "translations" / f"{language}.json").exists():
        texts.update(translation(language)[category])
    return {f"component.{integration}.{category}.{key}": text for key, text in texts.items()}


class Response:
    """One HTTP answer, as aiohttp hands it to the client."""

    def __init__(self, status, payload):
        self.status = status
        self.payload = payload

    async def read(self):
        return self.payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class HomeAssistantError(Exception):
    """The interface shows the translated text; the log gets the English one."""

    def __init__(self, *args, translation_domain=None, translation_key=None,
                 translation_placeholders=None):
        super().__init__(*args)
        self.translation_domain = translation_domain
        self.translation_key = translation_key
        self.translation_placeholders = translation_placeholders


class FlowAbort(Exception):
    def __init__(self, reason):
        self.reason = reason


class ConfigFlow:
    def __init_subclass__(cls, *, domain):
        cls.domain = domain

    def async_show_form(self, **kwargs):
        return {"type": "form", **kwargs}

    def async_show_menu(self, **kwargs):
        return {"type": "menu", **kwargs}

    def async_abort(self, *, reason):
        return {"type": "abort", "reason": reason}

    async def async_set_unique_id(self, unique_id):
        self.unique_id = unique_id

    def _abort_if_unique_id_configured(self, *, updates=None):
        if self.hass.entry and self.hass.entry.unique_id == self.unique_id:
            raise FlowAbort("already_configured")

    def async_create_entry(self, *, title, data):
        return {"type": "create_entry", "title": title, "data": data}

    def async_update_reload_and_abort(self, entry, *, data, reason):
        # Deliberately accepts only parameters of the oldest supported release.
        entry.data = data
        self.hass.updates.append(entry.entry_id)
        self.hass.reloads.append(entry.entry_id)
        return self.async_abort(reason=reason)


class TextSelector:
    def __init__(self, config):
        self.config = config

    def __call__(self, value):
        return vol.Schema(str)(value)


def module(name, **attrs):
    result = ModuleType(name)
    result.__dict__.update(attrs)
    return result


HA_CONST = module(
    "homeassistant.const",
    CONF_HOST="host",
    Platform=SimpleNamespace(
        NUMBER="number", SELECT="select", SENSOR="sensor", SWITCH="switch",
        BINARY_SENSOR="binary_sensor", CALENDAR="calendar",
    ),
)


def load_integration():
    root = INTEGRATION
    name = "_shevlogger_flow_tests"
    package = module(name)
    package.__path__ = [str(root)]
    entries = module(
        "homeassistant.config_entries", ConfigFlow=ConfigFlow, ConfigFlowResult=dict
    )
    replacements = {
        name: package,
        "homeassistant": module("homeassistant", config_entries=entries),
        "homeassistant.config_entries": entries,
        "homeassistant.const": HA_CONST,
        "homeassistant.helpers": module("homeassistant.helpers"),
        "homeassistant.helpers.aiohttp_client": module(
            "homeassistant.helpers.aiohttp_client",
            async_get_clientsession=lambda hass: hass.session,
        ),
        "homeassistant.helpers.selector": module(
            "homeassistant.helpers.selector",
            TextSelector=TextSelector,
            TextSelectorConfig=dict,
            TextSelectorType=SimpleNamespace(PASSWORD="password"),
        ),
        "homeassistant.helpers.service_info": module(
            "homeassistant.helpers.service_info"
        ),
        "homeassistant.helpers.service_info.zeroconf": module(
            "homeassistant.helpers.service_info.zeroconf", ZeroconfServiceInfo=object
        ),
    }
    with patch.dict(sys.modules, replacements):
        loaded = {}
        for part in ("const", "api", "config_flow"):
            spec = importlib.util.spec_from_file_location(
                f"{name}.{part}", root / f"{part}.py"
            )
            loaded[part] = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = loaded[part]
            spec.loader.exec_module(loaded[part])
        return loaded["api"], loaded["config_flow"]


API, FLOW = load_integration()


class DataUpdateCoordinator:
    def __class_getitem__(cls, item):
        return cls

    def __init__(self, hass, **kwargs):
        self.hass = hass
        self.config_entry = kwargs.get("config_entry")
        self.update_interval = kwargs["update_interval"]
        self.data = None
        self.last_update_success = True

    def async_set_updated_data(self, data):
        self.data = data

    async def async_config_entry_first_refresh(self):
        self.data = await self._async_update_data()


class DeviceRegistry:
    """One device per identifier; only the details that are passed change."""

    def __init__(self):
        self.devices = {}

    def async_get_or_create(self, *, config_entry_id, identifiers, **details):
        [identifier] = identifiers
        self.devices.setdefault((config_entry_id, identifier), {}).update(details)


class SensorEntity:
    """Home Assistant reads the properties; by default they return `_attr_*`."""

    _attr_native_unit_of_measurement = _attr_device_class = _attr_state_class = None

    @property
    def native_unit_of_measurement(self):
        return self._attr_native_unit_of_measurement

    @property
    def device_class(self):
        return self._attr_device_class

    @property
    def state_class(self):
        return self._attr_state_class


class CalendarEvent:
    def __init__(self, *, start, end, summary, description=None):
        self.start, self.end, self.summary, self.description = start, end, summary, description


ENTITY_MODULES = {}


@cache
def load_entity_platforms():
    """Load the whole integration with only Home Assistant framework boundaries doubled."""
    name = "_shevlogger_entity_tests"

    class CoordinatorEntity:
        def __class_getitem__(cls, item):
            return cls

        def __init__(self, coordinator):
            self.coordinator = coordinator

        @property
        def available(self):
            return self.coordinator.last_update_success

    replacements = {
        "homeassistant": module("homeassistant"),
        "homeassistant.const": HA_CONST,
        "homeassistant.components": module("homeassistant.components"),
        "homeassistant.components.sensor": module(
            "homeassistant.components.sensor", SensorEntity=SensorEntity
        ),
        "homeassistant.components.number": module(
            "homeassistant.components.number", NumberEntity=type("NumberEntity", (), {})
        ),
        "homeassistant.components.select": module(
            "homeassistant.components.select", SelectEntity=type("SelectEntity", (), {})
        ),
        "homeassistant.components.switch": module(
            "homeassistant.components.switch", SwitchEntity=type("SwitchEntity", (), {})
        ),
        "homeassistant.components.binary_sensor": module(
            "homeassistant.components.binary_sensor",
            BinarySensorEntity=type("BinarySensorEntity", (), {}),
        ),
        "homeassistant.components.calendar": module(
            "homeassistant.components.calendar",
            CalendarEntity=type("CalendarEntity", (), {}), CalendarEvent=CalendarEvent,
        ),
        "homeassistant.config_entries": module(
            "homeassistant.config_entries", ConfigEntry=object
        ),
        "homeassistant.core": module("homeassistant.core", HomeAssistant=object),
        "homeassistant.exceptions": module(
            "homeassistant.exceptions", HomeAssistantError=HomeAssistantError,
            ConfigEntryAuthFailed=type("ConfigEntryAuthFailed", (Exception,), {}),
            ConfigEntryNotReady=type("ConfigEntryNotReady", (Exception,), {}),
        ),
        "homeassistant.helpers": module("homeassistant.helpers"),
        "homeassistant.helpers.aiohttp_client": module(
            "homeassistant.helpers.aiohttp_client",
            async_get_clientsession=lambda hass: hass.session,
        ),
        "homeassistant.helpers.device_registry": module(
            "homeassistant.helpers.device_registry", DeviceInfo=dict,
            async_get=lambda hass: hass.device_registry,
        ),
        "homeassistant.helpers.entity_registry": module(
            "homeassistant.helpers.entity_registry",
            async_get=lambda hass: hass.entity_registry,
        ),
        "homeassistant.helpers.entity": module(
            "homeassistant.helpers.entity",
            EntityCategory=SimpleNamespace(CONFIG="config", DIAGNOSTIC="diagnostic"),
        ),
        "homeassistant.helpers.entity_platform": module(
            "homeassistant.helpers.entity_platform", AddEntitiesCallback=object
        ),
        "homeassistant.helpers.translation": module(
            "homeassistant.helpers.translation",
            async_get_cached_translations=cached_translations,
        ),
        "homeassistant.helpers.update_coordinator": module(
            "homeassistant.helpers.update_coordinator", CoordinatorEntity=CoordinatorEntity,
            DataUpdateCoordinator=DataUpdateCoordinator,
            UpdateFailed=type("UpdateFailed", (Exception,), {}),
        ),
    }
    with patch.dict(sys.modules, replacements):
        spec = importlib.util.spec_from_file_location(
            name, INTEGRATION / "__init__.py", submodule_search_locations=[str(INTEGRATION)]
        )
        package = sys.modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(package)
        ENTITY_MODULES["setup"] = package
        for part in (
            "api", "availability", "coordinator", "entity", "outages", "outage_coordinator",
            "outage_entities",
            "sensor", "number", "select", "switch", "binary_sensor", "calendar",
        ):
            ENTITY_MODULES[part] = importlib.import_module(f"{name}.{part}")
        return ENTITY_MODULES["sensor"], ENTITY_MODULES["number"]


class FakeHass:
    def __init__(self):
        self.entry = SimpleNamespace(
            entry_id="original-entry",
            domain="shevlogger",
            unique_id="SL-TEST",
            title="My custom logger name",
            options={"keep": True},
            data={"host": "192.168.1.101", "token": "stored-secret", "keep": "value"},
        )
        self.session = object()
        self.updates = []
        self.reloads = []
        self.config_entries = SimpleNamespace(
            async_get_entry=self.get_entry, async_entries=lambda domain: [self.entry] if self.entry else [],
        )

    def get_entry(self, entry_id):
        return self.entry if self.entry and self.entry.entry_id == entry_id else None
