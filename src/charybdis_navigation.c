#define DT_DRV_COMPAT charybdis_navigation

#include <stdlib.h>
#include <zephyr/device.h>
#include <zephyr/drivers/uart.h>
#include <zephyr/kernel.h>
#include <zephyr/sys/atomic.h>
#include <zephyr/sys/printk.h>
#include <zephyr/dt-bindings/input/input-event-codes.h>
#include <drivers/input_processor.h>
#include <zmk/events/usb_conn_state_changed.h>
#include <zmk/keymap.h>

#define NAV_NODE DT_INST(0, DT_DRV_COMPAT)
#define NAV_POLL_MS 8
#define NAV_IDLE_POLL_MS 50
#define NAV_LEASE_MS 450
#define NAV_BEACON_MS 240
#define SCROLL_START_MS 40
#define SCROLL_TICK_MS 12
#define SCROLL_FRACTION 256
#define SCROLL_COUNTS_PER_STEP 20

static const struct device *const nav_uart = DEVICE_DT_GET(DT_NODELABEL(charybdis_nav_uart));
static atomic_t client_active;

struct navigation_sample {
    int16_t x;
    int16_t y;
    char mode;
};

K_MSGQ_DEFINE(nav_samples, sizeof(struct navigation_sample), 16, 4);
K_SEM_DEFINE(nav_usb_changed, 0, 1);

static int navigation_usb_changed(const zmk_event_t *event) {
    k_sem_give(&nav_usb_changed);
    return ZMK_EV_EVENT_BUBBLE;
}

ZMK_LISTENER(charybdis_navigation_usb, navigation_usb_changed);
ZMK_SUBSCRIPTION(charybdis_navigation_usb, zmk_usb_conn_state_changed);

static struct {
    struct k_spinlock lock;
    int64_t last_sample;
    int32_t vx, vy;
    int32_t rem_x, rem_y;
    bool coasting;
} momentum;

static bool scroll_held(void) {
    return zmk_keymap_layer_active(DT_PROP(NAV_NODE, scroll_layer));
}

static void scroll_tick(struct k_work *work);
K_WORK_DELAYABLE_DEFINE(scroll_tail, scroll_tick);

static int32_t scroll_velocity(int16_t counts, int32_t interval) {
    const int32_t limit = 8 * SCROLL_FRACTION;
    int32_t value = counts * SCROLL_TICK_MS * SCROLL_FRACTION /
                    (SCROLL_COUNTS_PER_STEP * MAX(interval, NAV_POLL_MS));
    return CLAMP(value, -limit, limit);
}

static void observe_scroll(const struct navigation_sample *sample) {
    int64_t now = k_uptime_get();
    k_spinlock_key_t key = k_spin_lock(&momentum.lock);
    int64_t interval = now - momentum.last_sample;
    bool continuous = interval < SCROLL_START_MS && !momentum.coasting;
    int32_t vx = scroll_velocity(sample->x, continuous ? interval : SCROLL_TICK_MS);
    int32_t vy = scroll_velocity(sample->y, continuous ? interval : SCROLL_TICK_MS);

    momentum.vx = continuous ? (momentum.vx + vx) / 2 : vx;
    momentum.vy = continuous ? (momentum.vy + vy) / 2 : vy;
    momentum.last_sample = now;
    momentum.rem_x = momentum.rem_y = 0;
    momentum.coasting = false;
    k_spin_unlock(&momentum.lock, key);
    k_work_reschedule(&scroll_tail, K_MSEC(SCROLL_START_MS));
}

static void scroll_tick(struct k_work *work) {
    bool held = scroll_held();
    k_spinlock_key_t key = k_spin_lock(&momentum.lock);
    int64_t remaining = SCROLL_START_MS - (k_uptime_get() - momentum.last_sample);
    int32_t min_speed = momentum.coasting ? SCROLL_FRACTION / 4 : SCROLL_FRACTION;
    if (!held || MAX(abs(momentum.vx), abs(momentum.vy)) < min_speed) {
        momentum.last_sample = 0;
        momentum.vx = momentum.vy = 0;
        momentum.coasting = false;
        k_spin_unlock(&momentum.lock, key);
        return;
    }
    if (remaining > 0) {
        k_spin_unlock(&momentum.lock, key);
        k_work_schedule(&scroll_tail, K_MSEC(remaining));
        return;
    }

    momentum.coasting = true;
    momentum.rem_x += momentum.vx;
    momentum.rem_y += momentum.vy;
    int32_t x = momentum.rem_x / SCROLL_FRACTION;
    int32_t y = momentum.rem_y / SCROLL_FRACTION;
    momentum.rem_x %= SCROLL_FRACTION;
    momentum.rem_y %= SCROLL_FRACTION;
    momentum.vx = momentum.vx * 4 / 5;
    momentum.vy = momentum.vy * 4 / 5;
    k_spin_unlock(&momentum.lock, key);

    const struct device *device = DEVICE_DT_GET(NAV_NODE);
    if (x) {
        input_report_rel(device, INPUT_REL_HWHEEL, x, !y, K_NO_WAIT);
    }
    if (y) {
        input_report_rel(device, INPUT_REL_WHEEL, y, true, K_NO_WAIT);
    }
    k_work_schedule(&scroll_tail, K_MSEC(SCROLL_TICK_MS));
}

static char navigation_mode(void) {
    if (zmk_keymap_layer_active(DT_PROP(NAV_NODE, zoom_layer))) {
        return 'Z';
    }
    if (zmk_keymap_layer_active(DT_PROP(NAV_NODE, pan_layer))) {
        return 'P';
    }
    if (zmk_keymap_layer_active(DT_PROP(NAV_NODE, roll_layer))) {
        return 'R';
    }
    return 'O';
}

static int navigation_process(const struct device *dev, struct input_event *event, uint32_t p1,
                              uint32_t p2, struct zmk_input_processor_state *state) {
    static struct navigation_sample sample;
    static bool awaiting_sync;
    static bool routing_to_cad;
    static bool kinetic_scroll;

    if (!awaiting_sync) {
        kinetic_scroll = scroll_held();
        routing_to_cad = !kinetic_scroll && atomic_get(&client_active);
        sample.mode = routing_to_cad ? navigation_mode() : 0;
    }

    if ((routing_to_cad || kinetic_scroll) && event->type == INPUT_EV_REL) {
        if (event->code == INPUT_REL_X) {
            sample.x = CLAMP(event->value, INT16_MIN, INT16_MAX);
        } else if (event->code == INPUT_REL_Y) {
            sample.y = CLAMP(event->value, INT16_MIN, INT16_MAX);
        }
    }
    awaiting_sync = !event->sync;
    if (event->sync) {
        if (sample.x || sample.y) {
            if (routing_to_cad && atomic_get(&client_active)) {
                k_msgq_put(&nav_samples, &sample, K_NO_WAIT);
            } else if (kinetic_scroll) {
                observe_scroll(&sample);
            }
        }
        sample = (struct navigation_sample){0};
    }
    return routing_to_cad ? ZMK_INPUT_PROC_STOP : ZMK_INPUT_PROC_CONTINUE;
}

static const struct zmk_input_processor_driver_api navigation_api = {
    .handle_event = navigation_process,
};

DEVICE_DT_INST_DEFINE(0, NULL, NULL, NULL, NULL, POST_KERNEL, CONFIG_KERNEL_INIT_PRIORITY_DEFAULT,
                      &navigation_api);

static void send_line(const char *line) {
    for (; *line; ++line) {
        uart_poll_out(nav_uart, *line);
    }
}

static void navigation_thread(void *unused1, void *unused2, void *unused3) {
    const char request[] = "NAV1\n";
    size_t matched = 0;
    int64_t lease_until = 0;
    int64_t next_beacon = 0;

    if (!device_is_ready(nav_uart)) {
        return;
    }

    while (true) {
        const int64_t now = k_uptime_get();
        uint32_t dtr = 0;
        bool usb_ready = zmk_usb_is_hid_ready() && zmk_usb_get_status() != USB_DC_SUSPEND;
        if (usb_ready) {
            uart_line_ctrl_get(nav_uart, UART_LINE_CTRL_DTR, &dtr);
        }
        if (!dtr) {
            atomic_clear(&client_active);
            k_msgq_purge(&nav_samples);
            matched = 0;
            lease_until = 0;
            next_beacon = 0;
            k_sem_take(&nav_usb_changed, usb_ready ? K_MSEC(NAV_IDLE_POLL_MS) : K_FOREVER);
            continue;
        }

        unsigned char c;
        for (int bytes = 0; bytes < 64 && uart_poll_in(nav_uart, &c) == 0; bytes++) {
            if (c == request[matched]) {
                if (++matched == sizeof(request) - 1) {
                    lease_until = now + NAV_LEASE_MS;
                    matched = 0;
                }
            } else {
                matched = c == request[0] ? 1 : 0;
            }
        }

        if (now < lease_until) {
            atomic_set(&client_active, 1);
            struct navigation_sample sample;
            while (k_msgq_get(&nav_samples, &sample, K_NO_WAIT) == 0) {
                char line[24];
                snprintk(line, sizeof(line), "%c %d %d\n", sample.mode, sample.x, sample.y);
                send_line(line);
            }
        } else {
            atomic_clear(&client_active);
            k_msgq_purge(&nav_samples);
            if (now >= next_beacon) {
                send_line("CNAV1\n");
                next_beacon = now + NAV_BEACON_MS;
            }
        }
        k_sem_take(&nav_usb_changed, K_MSEC(NAV_POLL_MS));
    }
}

K_THREAD_DEFINE(charybdis_navigation, 1024, navigation_thread, NULL, NULL, NULL, 6, 0, 0);
