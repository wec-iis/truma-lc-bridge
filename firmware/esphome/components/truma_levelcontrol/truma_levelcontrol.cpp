// Truma LevelControl -> ESPHome (Home Assistant API) + UDP an Venus OS.
// Protokoll siehe docs/PROTOKOLL.md. Stand: NICHT an Hardware getestet,
// in dieser Umgebung NICHT kompiliert (siehe README, Abschnitt "Status").

#include "truma_levelcontrol.h"

#ifdef USE_ESP32

#include <algorithm>
#include <cstdio>
#include <cstring>
#include <esp_random.h>
#include <lwip/sockets.h>
#include <mbedtls/md.h>
#include "esphome/components/network/util.h"
#include "esphome/core/log.h"

namespace esphome {
namespace truma_levelcontrol {

static const char *const TAG = "truma_levelcontrol";

namespace espbt = esphome::esp32_ble_tracker;
static const espbt::ESPBTUUID SERVICE_UUID = espbt::ESPBTUUID::from_raw("22bfa601-6afe-4cc5-b3ff-3e140baedeb6");
static const espbt::ESPBTUUID MEASUREMENT_UUID = espbt::ESPBTUUID::from_raw("22bfa610-6afe-4cc5-b3ff-3e140baedeb6");
static const espbt::ESPBTUUID PASSWORD_UUID = espbt::ESPBTUUID::from_raw("22bfa619-6afe-4cc5-b3ff-3e140baedeb6");
static const espbt::ESPBTUUID TRIGGER_UUID = espbt::ESPBTUUID::from_raw("22bfa617-6afe-4cc5-b3ff-3e140baedeb6");
static const uint8_t KEY_MASK[5] = {'T', 'R', 'U', 'M', 'A'};

static void rc4(const uint8_t *key, size_t keylen, const uint8_t *in, uint8_t *out, size_t len) {
  uint8_t s[256];
  for (int i = 0; i < 256; i++) s[i] = i;
  uint8_t j = 0;
  for (int i = 0; i < 256; i++) {
    j = j + s[i] + key[i % keylen];
    std::swap(s[i], s[j]);
  }
  uint8_t i2 = 0;
  j = 0;
  for (size_t n = 0; n < len; n++) {
    i2++;
    j += s[i2];
    std::swap(s[i2], s[j]);
    out[n] = in[n] ^ s[(uint8_t) (s[i2] + s[j])];
  }
}

void TrumaLevelControl::setup() {
  snprintf(boot_id_, sizeof(boot_id_), "%08x", (unsigned) esp_random());
}

void TrumaLevelControl::update() {
  // Nur bei Bedarf verbinden und danach sofort wieder trennen: der Sensor
  // erlaubt genau eine Verbindung (App / iNet X Panel sollen nicht blockiert werden).
  if (this->node_state != espbt::ClientState::ESTABLISHED && !this->parent()->enabled) {
    ESP_LOGD(TAG, "Verbinde für neue Messung");
    this->parent()->set_enabled(true);
  }
}

void TrumaLevelControl::gattc_event_handler(esp_gattc_cb_event_t event, esp_gatt_if_t gattc_if,
                                            esp_ble_gattc_cb_param_t *param) {
  switch (event) {
    case ESP_GATTC_DISCONNECT_EVT:
      this->h_password_ = this->h_trigger_ = this->h_measurement_ = 0;
      break;

    case ESP_GATTC_SEARCH_CMPL_EVT: {
      auto *pw = this->parent()->get_characteristic(SERVICE_UUID, PASSWORD_UUID);
      auto *tr = this->parent()->get_characteristic(SERVICE_UUID, TRIGGER_UUID);
      auto *me = this->parent()->get_characteristic(SERVICE_UUID, MEASUREMENT_UUID);
      if (pw == nullptr || me == nullptr) {
        ESP_LOGW(TAG, "LevelControl-Charakteristiken nicht gefunden – abweichende Firmware?");
        this->finish_();
        break;
      }
      this->h_password_ = pw->handle;
      this->h_measurement_ = me->handle;
      this->h_trigger_ = tr != nullptr ? tr->handle : 0;
      this->node_state = espbt::ClientState::ESTABLISHED;
      if (this->password_.size() == 5) {
        this->password_from_cache_ = true;
        this->start_measurement_();
      } else {
        this->password_from_cache_ = false;
        this->read_handle_(this->h_password_);
      }
      break;
    }

    case ESP_GATTC_READ_CHAR_EVT: {
      if (param->read.conn_id != this->parent()->get_conn_id())
        break;
      if (param->read.status != ESP_GATT_OK) {
        ESP_LOGW(TAG, "Lesefehler Handle %d, Status %d", param->read.handle, param->read.status);
        this->finish_();
        break;
      }
      if (param->read.handle == this->h_password_) {
        if (param->read.value_len != 5) {
          ESP_LOGW(TAG, "Passwortlänge %d statt 5", param->read.value_len);
          this->finish_();
          break;
        }
        bool retry_after_bad_cache = this->password_from_cache_;
        this->password_.assign(param->read.value, param->read.value + 5);
        this->password_from_cache_ = false;
        if (retry_after_bad_cache) {
          this->read_handle_(this->h_measurement_);  // Messung mit frischem Schlüssel erneut lesen
        } else {
          this->start_measurement_();
        }
      } else if (param->read.handle == this->h_measurement_) {
        this->on_measurement_(param->read.value, param->read.value_len);
      }
      break;
    }

    default:
      break;
  }
}

void TrumaLevelControl::read_handle_(uint16_t handle) {
  auto err = esp_ble_gattc_read_char(this->parent()->get_gattc_if(), this->parent()->get_conn_id(), handle,
                                     ESP_GATT_AUTH_REQ_NONE);
  if (err != ESP_OK) {
    ESP_LOGW(TAG, "read_char %d fehlgeschlagen: %d", handle, err);
    this->finish_();
  }
}

void TrumaLevelControl::start_measurement_() {
  if (!this->trigger_ || this->h_trigger_ == 0) {
    this->read_handle_(this->h_measurement_);
    return;
  }
  auto write = [this](uint8_t v) {
    esp_ble_gattc_write_char(this->parent()->get_gattc_if(), this->parent()->get_conn_id(), this->h_trigger_, 1, &v,
                             ESP_GATT_WRITE_TYPE_NO_RSP, ESP_GATT_AUTH_REQ_NONE);
  };
  write(0x03);  // Init
  this->set_timeout("lc_go", 400, [write]() { write(0x02); });  // Messung auslösen
  this->set_timeout("lc_read", 400 + 3400, [this]() {
    if (this->h_measurement_ != 0)
      this->read_handle_(this->h_measurement_);
  });
}

void TrumaLevelControl::on_measurement_(const uint8_t *value, uint16_t len) {
  if (len < 5) {
    ESP_LOGW(TAG, "Messung zu kurz (%d Byte)", len);
    this->finish_();
    return;
  }
  uint8_t key[5];
  for (int i = 0; i < 5; i++) key[i] = this->password_[i] ^ KEY_MASK[i];
  std::vector<uint8_t> dec(len);
  rc4(key, 5, value, dec.data(), len);

  int percent = dec[0];
  float kg = ((uint16_t) dec[1] | ((uint16_t) dec[2] << 8)) * 0.1f;
  int battery = dec[3];
  int temp = (int8_t) dec[4];  // Hypothese H3: vorzeichenbehaftet
  bool plausible = percent <= 100 && battery <= 100 && temp >= -40 && temp <= 85 && kg <= 33.0f;
  if (!plausible) {
    if (this->password_from_cache_) {
      ESP_LOGW(TAG, "Unplausibel mit Cache-Schlüssel – Passwort wird neu gelesen");
      this->read_handle_(this->h_password_);
      return;
    }
    ESP_LOGW(TAG, "Unplausible Messung verworfen");
    this->finish_();
    return;
  }

  ESP_LOGI(TAG, "Füllstand %d %%, %.1f kg, Batterie %d %%, %d °C", percent, kg, battery, temp);
  if (level_) level_->publish_state(percent);
  if (gas_) gas_->publish_state(kg);
  if (battery_) battery_->publish_state(battery);
  if (temperature_) temperature_->publish_state(temp);
  if (quality_ && len > 6) quality_->publish_state((dec[6] >> 6) & 0x03);

  this->send_udp_(dec);
  this->finish_();
}

void TrumaLevelControl::send_udp_(const std::vector<uint8_t> &plain) {
  if (this->host_.empty() || !network::is_connected())
    return;
  char hex[2 * 32 + 1] = {0};
  size_t n = std::min<size_t>(plain.size(), 32);
  for (size_t i = 0; i < n; i++) snprintf(hex + 2 * i, 3, "%02x", plain[i]);

  const uint8_t *mac = this->parent()->get_remote_bda();
  char body[320];
  int blen = snprintf(body, sizeof(body),
                      "{\"v\":1,\"node\":\"%s\",\"boot\":\"%s\",\"seq\":%u,"
                      "\"mac\":\"%02X:%02X:%02X:%02X:%02X:%02X\",\"dec\":\"%s\"}",
                      this->node_.c_str(), this->boot_id_, (unsigned) ++this->seq_, mac[0], mac[1], mac[2], mac[3],
                      mac[4], mac[5], hex);
  if (blen <= 0 || blen >= (int) sizeof(body))
    return;

  std::string dgram(body, blen);
  if (!this->secret_.empty()) {
    uint8_t mac_out[32];
    mbedtls_md_hmac(mbedtls_md_info_from_type(MBEDTLS_MD_SHA256), (const uint8_t *) this->secret_.data(),
                    this->secret_.size(), (const uint8_t *) body, blen, mac_out);
    char sig[65];
    for (int i = 0; i < 32; i++) snprintf(sig + 2 * i, 3, "%02x", mac_out[i]);
    dgram += "\n";
    dgram += sig;
  }

  int sock = ::socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
  if (sock < 0)
    return;
  sockaddr_in dst{};
  dst.sin_family = AF_INET;
  dst.sin_port = htons(this->port_);
  if (inet_pton(AF_INET, this->host_.c_str(), &dst.sin_addr) == 1) {
    ::sendto(sock, dgram.data(), dgram.size(), 0, (sockaddr *) &dst, sizeof(dst));
  } else {
    ESP_LOGW(TAG, "venus_host '%s' ist keine IPv4-Adresse", this->host_.c_str());
  }
  ::close(sock);
}

void TrumaLevelControl::finish_() {
  // Verbindung freigeben, damit App/Panel den Sensor weiter nutzen können.
  this->parent()->set_enabled(false);
}

void TrumaLevelControl::dump_config() {
  ESP_LOGCONFIG(TAG, "Truma LevelControl");
  LOG_SENSOR("  ", "Level", this->level_);
  LOG_SENSOR("  ", "Gas", this->gas_);
  LOG_SENSOR("  ", "Battery", this->battery_);
  LOG_SENSOR("  ", "Temperature", this->temperature_);
  ESP_LOGCONFIG(TAG, "  Venus: %s:%u, signiert: %s, Trigger: %s", this->host_.empty() ? "-" : this->host_.c_str(),
                this->port_, this->secret_.empty() ? "nein" : "ja", YESNO(this->trigger_));
}

}  // namespace truma_levelcontrol
}  // namespace esphome

#endif  // USE_ESP32
