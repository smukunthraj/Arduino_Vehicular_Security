/*
  CanTx -- traffic generator for the inductive-probe BER experiments.

  Flash this same sketch on THREE Arduino Uno R4 Minima boards, changing only NODE_ID:
      board A: NODE_ID 0x10      board B: NODE_ID 0x11      board C: NODE_ID 0x12
  Every board on the bus (all three, plus any 4th node) must use the same BIT_RATE.

  Each board sends one standard CAN data frame every TX_PERIOD_MS:
      ID = NODE_ID, DLC 8, payload CA FE 00 00 00 00 00 00
  (the same frame the old time-of-flight sketches sent, so the analysis' reference frames are unchanged).

  Frame rate and bus load with TX_PERIOD_MS = 7 and three boards (frames are 122-123 bits on the bus):
      428.6 frames/s total at every bit rate
      bus load: 42% at 125k, 21% at 250k, 10.5% at 500k, 5.2% at 1000k
  A 4 s capture therefore holds about 1,700 frames (~190,000 bits).

  Unlike the time-of-flight sketches this one does NOT wait for the USB serial port, so it runs from any
  USB power source. It needs no sensor.
  LED: slow blink = sending normally; fast flicker = frames failing (no other node ACKing); solid = CAN.begin failed.
*/

#include <Arduino_CAN.h>

// ---------------- settings: the only lines you change ----------------
#define NODE_ID       0x10                  // 0x10, 0x11 or 0x12 (one per board)
#define BIT_RATE      CanBitRate::BR_500k   // BR_125k, BR_250k, BR_500k or BR_1000k (same on every board)
#define TX_PERIOD_MS  7                     // ms between frames from this board
// ---------------------------------------------------------------------

static uint8_t const PAYLOAD[8] = {0xCA, 0xFE, 0, 0, 0, 0, 0, 0};

uint32_t next_tx_us;
uint32_t sent = 0, failed = 0;

void setup() {
  pinMode(LED_BUILTIN, OUTPUT);
  Serial.begin(115200);                     // optional status output; never waited for

  if (!CAN.begin(BIT_RATE)) {
    digitalWrite(LED_BUILTIN, HIGH);        // solid LED = CAN failed to start
    for (;;) {}
  }
  next_tx_us = micros();
}

void loop() {
  uint32_t now = micros();
  if ((int32_t)(now - next_tx_us) < 0) return;
  next_tx_us += TX_PERIOD_MS * 1000UL;
  if ((int32_t)(now - next_tx_us) > 0) next_tx_us = now + TX_PERIOD_MS * 1000UL;  // fell behind: resync

  CanMsg const msg(CanStandardId(NODE_ID), sizeof(PAYLOAD), PAYLOAD);
  if (CAN.write(msg) < 0) {
    failed++;                               // transmit buffer full (e.g. no other node ACKing): try again next period
  } else {
    sent++;
  }

  if ((sent & 0x3F) == 0) digitalWrite(LED_BUILTIN, !digitalRead(LED_BUILTIN));   // blink every 64 frames
  if (Serial && (sent % 2000) == 0) {
    Serial.print("node 0x"); Serial.print(NODE_ID, HEX);
    Serial.print("  sent "); Serial.print(sent);
    Serial.print("  failed "); Serial.println(failed);
  }
}
