#define DT_DRV_COMPAT charybdis_pmw3610_spi

#include <errno.h>
#include <zephyr/drivers/gpio.h>
#include <zephyr/drivers/spi.h>
#include <zephyr/kernel.h>

#define ADAPTER_INIT_PRIORITY 60
#define CS_DELAY_US 12
#define READ_TURNAROUND_US 8
#define WRITE_SETTLE_US 20

struct charybdis_pmw3610_spi_config {
    const struct device *gpio_spi;
    struct gpio_dt_spec chip_select;
};

struct charybdis_pmw3610_spi_data {
    struct k_mutex lock;
    struct spi_config transfer;
};

static int charybdis_pmw3610_spi_transceive(const struct device *dev, const struct spi_config *config,
                                          const struct spi_buf_set *tx,
                                          const struct spi_buf_set *rx) {
    if (tx == NULL || tx->count != 1 || tx->buffers[0].buf == NULL) {
        return -EINVAL;
    }
    // The sensor driver places a one-byte receive gap before the data buffer.
    if (rx != NULL && (tx->buffers[0].len != 1 || rx->count != 2 ||
                       rx->buffers[0].buf != NULL || rx->buffers[0].len != 1 ||
                       rx->buffers[1].buf == NULL)) {
        return -EINVAL;
    }

    const struct charybdis_pmw3610_spi_config *bus = dev->config;
    struct charybdis_pmw3610_spi_data *data = dev->data;
    int err = k_mutex_lock(&data->lock, K_FOREVER);
    if (err) {
        return err;
    }

    data->transfer = *config;
    data->transfer.operation |= SPI_HALF_DUPLEX | SPI_HOLD_ON_CS;
    data->transfer.cs.delay = CS_DELAY_US;

    err = spi_write(bus->gpio_spi, &data->transfer, tx);
    if (!err && rx != NULL) {
        const struct spi_buf_set payload = {.buffers = &rx->buffers[1], .count = 1};
        // Keep NCS low while switching SDIO from output to input.
        k_busy_wait(READ_TURNAROUND_US);
        err = spi_read(bus->gpio_spi, &data->transfer, &payload);
    }
    int release_err = spi_release(bus->gpio_spi, &data->transfer);
    if (rx == NULL) {
        k_busy_wait(WRITE_SETTLE_US);
    }
    k_mutex_unlock(&data->lock);
    return err ? err : release_err;
}

static int charybdis_pmw3610_spi_init(const struct device *dev) {
    const struct charybdis_pmw3610_spi_config *bus = dev->config;
    struct charybdis_pmw3610_spi_data *data = dev->data;
    if (!device_is_ready(bus->gpio_spi) || !gpio_is_ready_dt(&bus->chip_select)) {
        return -ENODEV;
    }
    k_mutex_init(&data->lock);
    return gpio_pin_configure_dt(&bus->chip_select, GPIO_OUTPUT_INACTIVE);
}

static DEVICE_API(spi, charybdis_pmw3610_spi_api) = {
    .transceive = charybdis_pmw3610_spi_transceive,
};

static const struct charybdis_pmw3610_spi_config charybdis_pmw3610_config = {
    .gpio_spi = DEVICE_DT_GET(DT_INST_PHANDLE(0, gpio_spi)),
    .chip_select = GPIO_DT_SPEC_INST_GET(0, cs_gpios),
};
static struct charybdis_pmw3610_spi_data charybdis_pmw3610_data;

BUILD_ASSERT(CONFIG_SPI_INIT_PRIORITY < ADAPTER_INIT_PRIORITY);
BUILD_ASSERT(CONFIG_INPUT_PMW3610_INIT_PRIORITY > ADAPTER_INIT_PRIORITY);
DEVICE_DT_INST_DEFINE(0, charybdis_pmw3610_spi_init, NULL, &charybdis_pmw3610_data,
                      &charybdis_pmw3610_config, POST_KERNEL, ADAPTER_INIT_PRIORITY,
                      &charybdis_pmw3610_spi_api);
