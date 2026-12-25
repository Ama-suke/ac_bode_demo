#include <math.h>
#include <stdlib.h>

#if !defined(__AVR_ATmega328P__) || F_CPU != 16000000UL
#error "Select an Arduino Uno R3 (ATmega328P at 16 MHz)."
#endif

constexpr uint8_t pwmPin = 9;
constexpr uint8_t inputPin = A0;
constexpr uint8_t responsePin = A1;
constexpr uint32_t sampleIntervalUs = 1000;
constexpr uint32_t maxStepUs = 12000000;
constexpr float twoPi = 6.28318530718f;

char command[32];
uint8_t commandLength = 0;
bool commandOverflow = false;
bool active = false;
uint16_t stepId = 0;
float frequency = 0;
uint32_t startedAt = 0;
uint32_t nextSample = 0;

void stopOutput() {
  active = false;
  OCR1A = 128;
}

void handleCommand() {
  if (strcmp(command, "S") == 0) {
    stopOutput();
    return;
  }
  if (strncmp(command, "F,", 2) != 0) return;

  char* end;
  const unsigned long id = strtoul(command + 2, &end, 10);
  if (*end != ',' || id == 0 || id > 65535) return;
  const unsigned long milliHz = strtoul(end + 1, &end, 10);
  if (*end != '\0' || milliHz < 500 || milliHz > 100000) return;
  if (active && id == stepId) return;

  stepId = id;
  frequency = milliHz / 1000.0f;
  startedAt = nextSample = micros();
  active = true;
}

void setup() {
  pinMode(pwmPin, OUTPUT);
  // Timer1, phase-correct 8-bit PWM on OC1A (D9), prescaler 1.
  // Carrier: 16 MHz / 510 = 31.37 kHz.
  TCCR1A = _BV(COM1A1) | _BV(WGM10);
  TCCR1B = _BV(CS10);
  stopOutput();
  Serial.begin(500000);
}

void loop() {
  while (Serial.available()) {
    const char incoming = Serial.read();
    if (incoming == '\n') {
      if (!commandOverflow) {
        command[commandLength] = '\0';
        handleCommand();
      }
      commandLength = 0;
      commandOverflow = false;
    } else if (incoming != '\r') {
      if (commandLength < sizeof(command) - 1) {
        command[commandLength++] = incoming;
      } else {
        commandOverflow = true;
      }
    }
  }
  if (!active) return;

  const uint32_t now = micros();
  const uint32_t elapsed = now - startedAt;
  if (elapsed >= maxStepUs) {
    stopOutput();
    return;
  }
  if (static_cast<int32_t>(now - nextSample) < 0) return;
  nextSample += sampleIntervalUs;
  if (static_cast<int32_t>(now - nextSample) >= 0) {
    nextSample = now + sampleIntervalUs;
  }

  OCR1A = static_cast<uint8_t>(128 + 72 * sinf(twoPi * frequency * elapsed * 1e-6f));
  // Discard the first conversion after each channel switch.
  analogRead(inputPin);
  const int excitation = analogRead(inputPin);
  analogRead(responsePin);
  const int response = analogRead(responsePin);
  Serial.print(stepId);
  Serial.write(',');
  Serial.print(elapsed);
  Serial.write(',');
  Serial.print(excitation);
  Serial.write(',');
  Serial.println(response);
}
