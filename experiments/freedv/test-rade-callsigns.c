/* Off-air test using the same upstream text encoders as FreeDV. */
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "rade_api.h"

struct receiver;
struct receiver *yac_rade_open_mode(int);
void yac_rade_close(struct receiver *);
int yac_rade_nin(struct receiver *);
int yac_rade_capacity(struct receiver *);
int yac_rade_decode(struct receiver *, const float *, float *);
int yac_rade_take_call(struct receiver *, char *, int, float *);
void *yac_rade_v1_text_create(void);
void yac_rade_v1_text_destroy(void *);
void yac_rade_v1_text_generate_tx_string(void *, const char *, int, float *, int);
void *rade_text_create(void);
void rade_text_destroy(void *);
void rade_text_generate_tx_string(void *, const char *, int);
float rade_text_tx_next_symbol(void *);

static int loopback(int version) {
    const char call[] = "K1ABC";
    struct receiver *rx = yac_rade_open_mode(version);
    struct rade *tx = rade_open(NULL, RADE_VERBOSE_0 | (version == 2 ? RADE_MODE_V2 : 0));
    void *text = version == 1 ? yac_rade_v1_text_create() : rade_text_create();
    if (!rx || !tx || !text)
        return 0;
    int count = rade_n_tx_out(tx);
    int blocks = 24 * 8000 / count;
    float *audio = calloc(blocks * count + rade_n_tx_eoo_out(tx) + 8000, sizeof(float));
    float *speech = calloc(yac_rade_capacity(rx), sizeof(float));
    float *features = calloc(rade_n_features_in_out(tx), sizeof(float));
    RADE_COMP *iq = calloc(rade_n_tx_eoo_out(tx) + count, sizeof(RADE_COMP));
    float *tail = calloc(rade_n_eoo_bits(tx) + 1, sizeof(float));
    if (!audio || !speech || !features || !iq || !tail)
        return 0;

    if (version == 2)
        rade_text_generate_tx_string(text, call, strlen(call));
    int total = 0;
    for (int block = 0; block < blocks; ++block) {
        if (version == 2)
            rade_tx_set_data_symbol(tx, rade_text_tx_next_symbol(text));
        int samples = rade_tx(tx, iq, features);
        for (int i = 0; i < samples; ++i)
            audio[total++] = iq[i].real;
    }
    if (version == 1) {
        yac_rade_v1_text_generate_tx_string(text, call, strlen(call), tail, rade_n_eoo_bits(tx) / 2);
        rade_tx_set_eoo_bits(tx, tail);
    }
    int samples = rade_tx_eoo(tx, iq);
    for (int i = 0; i < samples; ++i)
        audio[total++] = iq[i].real;
    total += 8000;

    int passed = 0;
    for (int offset = 0, needed; (needed = yac_rade_nin(rx)) <= total - offset; offset += needed) {
        char decoded[21];
        float snr;
        yac_rade_decode(rx, audio + offset, speech);
        if (yac_rade_take_call(rx, decoded, sizeof(decoded), &snr)
                && strcmp(decoded, call) == 0 && isfinite(snr)) {
            printf("RADE V%d decoded %s (%.1f dB)\n", version, decoded, snr);
            passed = 1;
            break;
        }
    }
    if (version == 1)
        yac_rade_v1_text_destroy(text);
    else
        rade_text_destroy(text);
    rade_close(tx);
    yac_rade_close(rx);
    free(tail);
    free(iq);
    free(features);
    free(speech);
    free(audio);
    return passed;
}

int main(void) {
    int v1 = loopback(1);
    int v2 = loopback(2);
    return v1 && v2 ? EXIT_SUCCESS : EXIT_FAILURE;
}
