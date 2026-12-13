# truma_inet_delay.so (Test, nur zur Laufzeit)

Verzögert in `bluetoothd` die Anforderung der Verschlüsselung um 800 ms, und zwar **nur** für die ATT-Verbindung
der in `TRUMA_INET_ADDRESS` eingetragenen iNet Box. Hintergrund: `docs/HEIZUNG-MACHBARKEIT.md`, Abschnitt 2b.

- Quelle: `truma_inet_delay.c`, Bau: `./build.sh` (clang + ld.lld, ohne ARM-Sysroot)
- Ziel: Venus OS auf Raspberry Pi, `armv7l`, `/lib/ld-linux-armhf.so.3`
- SHA-256 der eingecheckten `truma_inet_delay.so`: siehe Ausgabe von `build.sh` bzw. Commit-Nachricht
- Lokal geprüft (x86-64-Build derselben Quelle, Kernel-Aufrufe nachgebildet): Verzögerung nur bei
  Box-Adresse + CID 4 + Anhebung auf ≥ MEDIUM + noch unverschlüsselt; Rückgabewert und `errno` unverändert.
  Die ARM-Fassung ist nur gebaut und mit `readelf` geprüft, nicht ausgeführt.

Nebenwirkung: `bluetoothd` arbeitet in einem Thread. Während der 800 ms stocken alle anderen Bluetooth-Dienste
(VenusOS_BLE, Ruuvi) kurz, einmal je Verbindungsaufbau der Box.

Einbinden nur zum Test, per Bind-Mount einer Kopie von `/etc/default/bluetooth` mit
`export LD_PRELOAD=…`, `export TRUMA_INET_ADDRESS=…` und optional `export TRUMA_INET_LOG=…`,
dann `/etc/init.d/bluetooth restart`. Ein Neustart des Pi stellt den Originalzustand her.
