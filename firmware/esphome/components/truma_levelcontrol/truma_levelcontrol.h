#pragma once

#ifdef USE_ESP32

#include <esp_gattc_api.h>
#include <string>
#include <vector>
#include "esphome/components/ble_client/ble_client.h"
#include "esphome/components/esp32_ble_tracker/esp32_ble_tracker.h"
#include "esphome/components/sensor/sensor.h"
#include "esphome/core/component.h"

namespace esphome {
namespace truma_levelcontrol {

class TrumaLevelControl : public PollingComponent, public ble_client::BLEClientNode {
 public:
  void setup() override;
  void update() override;
  void dump_config() override;
  void gattc_event_handler(esp_gattc_cb_event_t event, esp_gatt_if_t gattc_if,
                           esp_ble_gattc_cb_param_t *param) override;

  void set_level_sensor(sensor::Sensor *s) { level_ = s; }
  void set_gas_sensor(sensor::Sensor *s) { gas_ = s; }
  void set_battery_sensor(sensor::Sensor *s) { battery_ = s; }
  void set_temperature_sensor(sensor::Sensor *s) { temperature_ = s; }
  void set_quality_sensor(sensor::Sensor *s) { quality_ = s; }
  void set_venus_target(const std::string &host, uint16_t port) { host_ = host; port_ = port; }
  void set_secret(const std::string &s) { secret_ = s; }
  void set_node_name(const std::string &n) { node_ = n; }
  void set_trigger(bool t) { trigger_ = t; }

 protected:
  void start_measurement_();
  void read_handle_(uint16_t handle);
  void on_measurement_(const uint8_t *value, uint16_t len);
  void send_udp_(const std::vector<uint8_t> &plain);
  void finish_();

  sensor::Sensor *level_{nullptr}, *gas_{nullptr}, *battery_{nullptr}, *temperature_{nullptr}, *quality_{nullptr};
  std::string host_, secret_, node_;
  uint16_t port_{18543};
  bool trigger_{true};

  uint16_t h_password_{0}, h_trigger_{0}, h_measurement_{0};
  std::vector<uint8_t> password_;  // RAM-Cache (H2: Passwort konstant je Gerät)
  bool password_from_cache_{false};
  uint32_t seq_{0};
  char boot_id_[9]{};
};

}  // namespace truma_levelcontrol
}  // namespace esphome

#endif  // USE_ESP32
