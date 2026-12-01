"""ESPHome-Sensorplattform: Truma LevelControl über ble_client lesen.

Aufbau angelehnt an die offiziellen ESPHome-Komponenten radon_eye_rd200 /
airthings_wave_base (PollingComponent + ble_client.BLEClientNode).
"""

import esphome.codegen as cg
from esphome.components import ble_client, sensor
import esphome.config_validation as cv
from esphome.const import (
    CONF_BATTERY_LEVEL,
    CONF_ID,
    CONF_PORT,
    CONF_TEMPERATURE,
    DEVICE_CLASS_BATTERY,
    DEVICE_CLASS_TEMPERATURE,
    DEVICE_CLASS_WEIGHT,
    ENTITY_CATEGORY_DIAGNOSTIC,
    STATE_CLASS_MEASUREMENT,
    UNIT_CELSIUS,
    UNIT_PERCENT,
)

DEPENDENCIES = ["ble_client", "network"]

CONF_LEVEL = "level"
CONF_GAS = "gas"
CONF_QUALITY = "quality"
CONF_VENUS_HOST = "venus_host"
CONF_SECRET = "secret"
CONF_NODE_NAME = "node_name"
CONF_TRIGGER = "trigger_measurement"

ns = cg.esphome_ns.namespace("truma_levelcontrol")
TrumaLevelControl = ns.class_("TrumaLevelControl", cg.PollingComponent, ble_client.BLEClientNode)

CONFIG_SCHEMA = (
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(TrumaLevelControl),
            cv.Optional(CONF_LEVEL): sensor.sensor_schema(
                unit_of_measurement=UNIT_PERCENT, icon="mdi:gauge",
                accuracy_decimals=0, state_class=STATE_CLASS_MEASUREMENT),
            cv.Optional(CONF_GAS): sensor.sensor_schema(
                unit_of_measurement="kg", device_class=DEVICE_CLASS_WEIGHT,
                accuracy_decimals=1, state_class=STATE_CLASS_MEASUREMENT),
            cv.Optional(CONF_BATTERY_LEVEL): sensor.sensor_schema(
                unit_of_measurement=UNIT_PERCENT, device_class=DEVICE_CLASS_BATTERY,
                accuracy_decimals=0, state_class=STATE_CLASS_MEASUREMENT,
                entity_category=ENTITY_CATEGORY_DIAGNOSTIC),
            cv.Optional(CONF_TEMPERATURE): sensor.sensor_schema(
                unit_of_measurement=UNIT_CELSIUS, device_class=DEVICE_CLASS_TEMPERATURE,
                accuracy_decimals=0, state_class=STATE_CLASS_MEASUREMENT),
            cv.Optional(CONF_QUALITY): sensor.sensor_schema(
                accuracy_decimals=0, entity_category=ENTITY_CATEGORY_DIAGNOSTIC),
            cv.Optional(CONF_VENUS_HOST): cv.string,  # IPv4 des Venus-GX
            cv.Optional(CONF_PORT, default=18543): cv.port,
            cv.Optional(CONF_SECRET, default=""): cv.string,
            cv.Optional(CONF_NODE_NAME, default="esp-lc"): cv.string,
            cv.Optional(CONF_TRIGGER, default=True): cv.boolean,
        }
    )
    .extend(cv.polling_component_schema("30min"))
    .extend(ble_client.BLE_CLIENT_SCHEMA)
)


async def to_code(config):
    var = await ble_client.new_ble_node_component(config)
    for key, setter in (
        (CONF_LEVEL, var.set_level_sensor),
        (CONF_GAS, var.set_gas_sensor),
        (CONF_BATTERY_LEVEL, var.set_battery_sensor),
        (CONF_TEMPERATURE, var.set_temperature_sensor),
        (CONF_QUALITY, var.set_quality_sensor),
    ):
        if key in config:
            cg.add(setter(await sensor.new_sensor(config[key])))
    if CONF_VENUS_HOST in config:
        cg.add(var.set_venus_target(config[CONF_VENUS_HOST], config[CONF_PORT]))
    cg.add(var.set_secret(config[CONF_SECRET]))
    cg.add(var.set_node_name(config[CONF_NODE_NAME]))
    cg.add(var.set_trigger(config[CONF_TRIGGER]))
