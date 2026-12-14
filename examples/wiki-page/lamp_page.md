## 1. Overview

The **LMP\_CTRL (Lamp Controller)** drives two lamps:

-
    -
        - **Front:** one white lamp.
        - **Rear:** one red lamp.

## 2. **Power**

### 2.1 Sleep

- **Keep-Alive Conditions:** The controller **SHALL NOT** enter sleep if:
    - Hardware signal `WAKE_IN == HIGH`.
    - **OR** CAN signal `KeepAlive == 1`.
- **Sleep Entry Rule:** sleep is permitted **ONLY** when:

  `Sleep = (WAKE_IN == LOW AND KeepAlive == 0)`

### 2.2 Diagnostics

- **Lamp Diagnostics (DRV1):**
    - The MCU must sample FLT\_N every **10 ms** (debounce TBD).
    - On a fault, report it in LampFault -\> gateway.
- **Bus Timeout:**
    - If LMP\_CMD is lost for **\> 200 ms**, the controller shall switch both lamps off.

## 3. Messages

| ID | Name | Cycle |
|---|---|---|
| 0x120 | LMP\_CMD | 100 ms |
| 0x121 | LMP\_STATUS | 50 ms |

See <https://example.invalid/pinout> and [the sheet](https://example.invalid/sheet).
