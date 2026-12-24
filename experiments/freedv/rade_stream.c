/* Streaming RADE speech codec. The FARGAN warm-up follows rade_rx_wav. */
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include "rade_api.h"
#include "fargan.h"
#include "lpcnet.h"
#include "arch.h"
#include "cpu_support.h"

#ifdef _WIN32
#define EXPORT __declspec(dllexport)
#else
#define EXPORT __attribute__((visibility("default")))
#endif

/* Built with the corresponding upstream FreeDV reliable-text decoders. */
typedef void (*text_callback)(void *, const char *, int, void *);
void *yac_rade_v1_text_create(void);
void yac_rade_v1_text_destroy(void *);
void yac_rade_v1_text_set_rx_callback(void *, text_callback, void *);
void rade_text_rx(void *, float *, int);
void *rade_text_create(void);
void rade_text_destroy(void *);
void rade_text_set_rx_callback(void *, text_callback, void *);
void rade_text_rx_symbol(void *, float);
void rade_text_rx_reset(void *);
void rade_text_enable_rx_combine_confirm(void *, int);

/* Upstream's optional diagnostic output is handled by YAC instead. */
void ulog_log(int level, const char *file, int line, const char *topic, const char *message, ...) {
    (void)level;
    (void)file;
    (void)line;
    (void)topic;
    (void)message;
}

struct receiver {
    struct rade *modem;
    RADE_COMP *iq;
    float *features;
    float *eoo;
    FARGANState vocoder;
    float warmup[5 * NB_FEATURES];
    int frames;
    void *text;
    int version;
    int synced;
    float snr;
    float heard_snr;
    char call[21];
};

static void received_text(void *text, const char *call, int length, void *state) {
    (void)text;
    struct receiver *rx = state;
    if (length <= 0 || length >= (int)sizeof(rx->call))
        return;
    memcpy(rx->call, call, length);
    rx->call[length] = '\0';
    rx->heard_snr = rx->snr;
}

EXPORT int yac_rade_take_call(struct receiver *rx, char *call, int capacity, float *snr) {
    int length = (int)strlen(rx->call);
    if (!length || capacity <= length)
        return 0;
    memcpy(call, rx->call, length + 1);
    *snr = rx->heard_snr;
    rx->call[0] = '\0';
    return length;
}

EXPORT void yac_rade_close(struct receiver *rx) {
    if (!rx)
        return;
    if (rx->modem)
        rade_close(rx->modem);
    if (rx->text) {
        if (rx->version == 1)
            yac_rade_v1_text_destroy(rx->text);
        else
            rade_text_destroy(rx->text);
    }
    rade_finalize();
    free(rx->iq);
    free(rx->features);
    free(rx->eoo);
    free(rx);
}

EXPORT struct receiver *yac_rade_open_mode(int version) {
    if (version != 1 && version != 2)
        return NULL;
    struct receiver *rx = calloc(1, sizeof(*rx));
    if (!rx)
        return NULL;
    rx->version = version;
    rx->snr = NAN;
    rade_initialize();
    int flags = RADE_VERBOSE_0 | (version == 2 ? RADE_MODE_V2 : 0);
    rx->modem = rade_open(NULL, flags);
    if (rx->modem) {
        rx->iq = calloc(rade_nin_max(rx->modem), sizeof(*rx->iq));
        rx->features = calloc(rade_n_features_in_out(rx->modem), sizeof(float));
        rx->eoo = calloc(rade_n_eoo_bits(rx->modem) + 1, sizeof(float));
        rx->text = version == 1 ? yac_rade_v1_text_create() : rade_text_create();
        if (rx->iq && rx->features && rx->eoo && rx->text) {
            if (version == 1)
                yac_rade_v1_text_set_rx_callback(rx->text, received_text, rx);
            else {
                rade_text_set_rx_callback(rx->text, received_text, rx);
                rade_text_enable_rx_combine_confirm(rx->text, 1);
            }
            fargan_init(&rx->vocoder);
            return rx;
        }
    }
    yac_rade_close(rx);
    return NULL;
}

EXPORT struct receiver *yac_rade_open(void) {
    return yac_rade_open_mode(1);
}

EXPORT int yac_rade_nin(struct receiver *rx) {
    return rade_nin(rx->modem);
}

EXPORT int yac_rade_capacity(struct receiver *rx) {
    return rade_n_features_in_out(rx->modem) / RADE_NB_TOTAL_FEATURES * LPCNET_FRAME_SIZE;
}

EXPORT int yac_rade_decode(struct receiver *rx, const float *audio, float *speech) {
    int count = rade_nin(rx->modem);
    for (int i = 0; i < count; i++)
        rx->iq[i].real = audio[i];
    int eoo = 0;
    int features = rade_rx(rx->modem, rx->features, &eoo,
                           rx->version == 1 ? rx->eoo : NULL, rx->iq);
    int synced = rade_sync(rx->modem);
    if (synced)
        rx->snr = rade_snrdB_3k_est(rx->modem);
    if (rx->version == 1 && eoo && rx->synced)
        rade_text_rx(rx->text, rx->eoo, rade_n_eoo_bits(rx->modem) / 2);
    if (rx->version == 2) {
        if (features > 0) {
            float symbol = rade_rx_get_data_symbol(rx->modem);
            if (symbol != 0 && isfinite(symbol))
                rade_text_rx_symbol(rx->text, symbol);
        }
        if (rx->synced && !synced)
            rade_text_rx_reset(rx->text);
    }
    rx->synced = synced;
    if (!synced)
        rx->snr = NAN;
    int produced = 0;
    for (int i = 0; i < features; i += RADE_NB_TOTAL_FEATURES) {
        const float *frame = rx->features + i;
        if (rx->frames < 5) {
            memcpy(rx->warmup + rx->frames * NB_FEATURES, frame, NB_FEATURES * sizeof(float));
            if (++rx->frames == 5) {
                float zeros[FARGAN_CONT_SAMPLES] = {0};
                fargan_cont(&rx->vocoder, zeros, rx->warmup);
            }
        } else {
            fargan_synthesize(&rx->vocoder, speech + produced, frame);
            produced += LPCNET_FRAME_SIZE;
        }
    }
    return produced;
}

struct transmitter {
    struct rade *modem;
    LPCNetEncState *encoder;
    RADE_COMP *iq;
    float *features;
    int arch;
    int used;
};

EXPORT void yac_rade_tx_close(struct transmitter *tx) {
    if (!tx)
        return;
    if (tx->modem)
        rade_close(tx->modem);
    if (tx->encoder)
        lpcnet_encoder_destroy(tx->encoder);
    rade_finalize();
    free(tx->iq);
    free(tx->features);
    free(tx);
}

EXPORT struct transmitter *yac_rade_tx_open(int version) {
    if (version != 1 && version != 2)
        return NULL;
    struct transmitter *tx = calloc(1, sizeof(*tx));
    if (!tx)
        return NULL;
    rade_initialize();
    tx->arch = opus_select_arch();
    tx->encoder = lpcnet_encoder_create();
    tx->modem = rade_open(NULL, RADE_VERBOSE_0 | (version == 2 ? RADE_MODE_V2 : 0));
    if (tx->modem && tx->encoder) {
        int count = rade_n_tx_out(tx->modem);
        int tail = rade_n_tx_eoo_out(tx->modem);
        tx->iq = calloc(count > tail ? count : tail, sizeof(*tx->iq));
        tx->features = calloc(rade_n_features_in_out(tx->modem), sizeof(float));
        if (tx->iq && tx->features)
            return tx;
    }
    yac_rade_tx_close(tx);
    return NULL;
}

EXPORT int yac_rade_tx_capacity(struct transmitter *tx) {
    return rade_n_tx_out(tx->modem) + rade_n_tx_eoo_out(tx->modem);
}

static void copy_wave(const RADE_COMP *iq, int count, float *audio) {
    for (int i = 0; i < count; ++i) {
        float value = iq[i].real * (RADE_INT16_SCALE / 32768.0f);
        audio[i] = value > 1 ? 1 : value < -1 ? -1 : value;
    }
}

EXPORT int yac_rade_tx_encode(struct transmitter *tx, const opus_int16 *pcm, float *audio) {
    lpcnet_compute_single_frame_features(tx->encoder, pcm, tx->features + tx->used, tx->arch);
    tx->used += RADE_NB_TOTAL_FEATURES;
    if (tx->used < rade_n_features_in_out(tx->modem))
        return 0;
    tx->used = 0;
    int count = rade_tx(tx->modem, tx->iq, tx->features);
    copy_wave(tx->iq, count, audio);
    return count;
}

EXPORT int yac_rade_tx_finish(struct transmitter *tx, float *audio) {
    int count = 0;
    if (tx->used) {
        int remaining = rade_n_features_in_out(tx->modem) - tx->used;
        memset(tx->features + tx->used, 0, remaining * sizeof(float));
        count = rade_tx(tx->modem, tx->iq, tx->features);
        copy_wave(tx->iq, count, audio);
        tx->used = 0;
    }
    int tail = rade_tx_eoo(tx->modem, tx->iq);
    copy_wave(tx->iq, tail, audio + count);
    return count + tail;
}
