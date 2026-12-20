"""Small HA boundary doubles; integration code and voluptuous run unchanged.

These tests run on Windows without a Home Assistant installation. Framework
entry/update calls mirror the public 2024.8 signatures (not newer-only helpers).
They test our flow decisions, not the Home Assistant frontend or registries.
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import voluptuous as vol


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
        # Deliberately accepts only the API parameters supported in HA 2024.8.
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


def load_integration():
    root = Path(__file__).resolve().parents[1] / "custom_components" / "shevlogger"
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
        "homeassistant.const": module(
            "homeassistant.const",
            CONF_HOST="host",
            Platform=SimpleNamespace(
                NUMBER="number", SELECT="select", SENSOR="sensor", SWITCH="switch",
                BINARY_SENSOR="binary_sensor", CALENDAR="calendar",
            ),
        ),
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
        self.data = None
        self.last_update_success = True


class CalendarEvent:
    def __init__(self, *, start, end, summary, description=None):
        self.start, self.end, self.summary, self.description = start, end, summary, description


ENTITY_MODULES = {}


def load_entity_platforms():
    """Load the actual entities with only Home Assistant framework boundaries doubled."""
    root = Path(__file__).resolve().parents[1] / "custom_components" / "shevlogger"
    name = "_shevlogger_entity_tests"
    package = module(name, ShevLoggerRuntimeData=object)
    package.__path__ = [str(root)]

    class CoordinatorEntity:
        def __class_getitem__(cls, item):
            return cls

        def __init__(self, coordinator):
            self.coordinator = coordinator

    replacements = {
        name: package,
        f"{name}.api": module(
            f"{name}.api", ShevLoggerError=Exception, ShevLoggerCloudApi=type("CloudApi", (), {}),
            ShevLoggerApi=object, ShevLoggerAuthError=type("AuthError", (Exception,), {}),
        ),
        f"{name}.const": module(
            f"{name}.const", DOMAIN="shevlogger", CLOUD_URL="https://smartshev.pp.ua",
            OUTAGE_SCAN_INTERVAL_SECONDS=60,
        ),
        f"{name}.coordinator": module(
            f"{name}.coordinator", ShevLoggerCoordinator=object
        ),
        "homeassistant": module("homeassistant"),
        "homeassistant.components": module("homeassistant.components"),
        "homeassistant.components.sensor": module(
            "homeassistant.components.sensor", SensorEntity=type("SensorEntity", (), {})
        ),
        "homeassistant.components.number": module(
            "homeassistant.components.number", NumberEntity=type("NumberEntity", (), {})
        ),
        "homeassistant.components.select": module(
            "homeassistant.components.select", SelectEntity=type("SelectEntity", (), {})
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
            "homeassistant.exceptions", HomeAssistantError=Exception,
            ConfigEntryAuthFailed=type("ConfigEntryAuthFailed", (Exception,), {}),
        ),
        "homeassistant.helpers": module("homeassistant.helpers"),
        "homeassistant.helpers.device_registry": module(
            "homeassistant.helpers.device_registry", DeviceInfo=dict
        ),
        "homeassistant.helpers.entity": module(
            "homeassistant.helpers.entity", EntityCategory=SimpleNamespace(CONFIG="config")
        ),
        "homeassistant.helpers.entity_platform": module(
            "homeassistant.helpers.entity_platform", AddEntitiesCallback=object
        ),
        "homeassistant.helpers.update_coordinator": module(
            "homeassistant.helpers.update_coordinator", CoordinatorEntity=CoordinatorEntity,
            DataUpdateCoordinator=DataUpdateCoordinator,
            UpdateFailed=type("UpdateFailed", (Exception,), {}),
        ),
    }
    with patch.dict(sys.modules, replacements):
        loaded = {}
        for part in (
            "sensor_metadata", "entity", "outages", "outage_coordinator",
            "outage_entities", "sensor", "number", "select", "binary_sensor", "calendar",
        ):
            spec = importlib.util.spec_from_file_location(
                f"{name}.{part}", root / f"{part}.py"
            )
            loaded[part] = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = loaded[part]
            spec.loader.exec_module(loaded[part])
        ENTITY_MODULES.update(loaded)
        return loaded["sensor"], loaded["number"]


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
