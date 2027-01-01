/* cadl-synth C99 implementation (GCC/Clang/MSVC portable) */
#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS
#endif
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define CADL_SY_SR          44100
#define CADL_SY_MAX_SAMPLES 132300 /* 3.0s at 44.1kHz */
#ifndef CADL_TAU
#define CADL_TAU 6.28318530717958647692f
#endif

static struct {
    uint32_t rng;
    int32_t  count;
    int16_t  pcm[CADL_SY_MAX_SAMPLES];
    float    peak;
    float    rms;
} g_cadl_sy;

void cadl_synth_seed(uint32_t seed) { g_cadl_sy.rng = seed ? seed : 0x51A7BEEFu; }

static float cadl_sy_randf(void) {
    uint32_t x = g_cadl_sy.rng ? g_cadl_sy.rng : 0x51A7BEEFu;
    x ^= x << 13; x ^= x >> 17; x ^= x << 5;
    g_cadl_sy.rng = x;
    return ((float)(x & 0xFFFFu) / 32767.5f) - 1.0f;
}

int32_t cadl_synth_gen_tone(int32_t wave, float freq_start, float freq_end,
                            float duration_sec, float attack, float decay,
                            float lpf_cutoff, float gain) {
    if (duration_sec <= 0.005f) duration_sec = 0.05f;
    int32_t n = (int32_t)(duration_sec * (float)CADL_SY_SR);
    if (n > CADL_SY_MAX_SAMPLES) n = CADL_SY_MAX_SAMPLES;
    if (n < 1) n = 1;
    g_cadl_sy.count = n;

    float phase = 0.0f;
    float lp_state = 0.0f;
    float dt = 1.0f / (float)CADL_SY_SR;
    float rc = (lpf_cutoff > 20.0f) ? (1.0f / (CADL_TAU * lpf_cutoff)) : 0.0f;
    float alpha = (rc > 0.0f) ? (dt / (rc + dt)) : 1.0f;

    float peak = 0.0f;
    double sum_sq = 0.0;

    for (int32_t i = 0; i < n; i++) {
        float t = (float)i / (float)n;
        float sec = (float)i * dt;
        float freq = freq_start + (freq_end - freq_start) * t;
        phase += freq * dt;
        phase -= floorf(phase);

        float osc = 0.0f;
        if (wave == 0) osc = sinf(phase * CADL_TAU);
        else if (wave == 1) osc = phase < 0.5f ? 1.0f : -1.0f;
        else if (wave == 2) osc = 2.0f * phase - 1.0f;
        else if (wave == 3) osc = 4.0f * fabsf(phase - 0.5f) - 1.0f;
        else osc = cadl_sy_randf();

        /* Simple Attack-Decay envelope */
        float env = 1.0f;
        if (attack > 1e-4f && sec < attack) env = sec / attack;
        else {
            float rem = duration_sec - sec;
            float dec_win = decay > 1e-4f ? decay : (duration_sec - attack);
            if (dec_win > 1e-4f && rem < dec_win) env = rem / dec_win;
        }
        if (env < 0.0f) env = 0.0f;

        float s = osc * env * gain;
        lp_state += alpha * (s - lp_state);
        float out = lp_state;
        if (out > 1.0f) out = 1.0f;
        if (out < -1.0f) out = -1.0f;
        float aout = fabsf(out);
        if (aout > peak) peak = aout;
        sum_sq += (double)out * (double)out;
        g_cadl_sy.pcm[i] = (int16_t)(out * 32767.0f);
    }
    g_cadl_sy.peak = peak;
    g_cadl_sy.rms = (float)sqrt(sum_sq / (double)n);
    return n;
}

int32_t cadl_synth_gen_laser(float base_freq, float jitter) {
    float f0 = base_freq * (1.0f + cadl_sy_randf() * jitter);
    return cadl_synth_gen_tone(1, f0, f0 * 0.22f, 0.14f, 0.005f, 0.12f, 4200.0f, 0.7f);
}

int32_t cadl_synth_gen_footstep(float jitter) {
    float cut = 650.0f * (1.0f + cadl_sy_randf() * jitter);
    return cadl_synth_gen_tone(4, 180.0f, 70.0f, 0.07f, 0.003f, 0.06f, cut, 0.65f);
}

int32_t cadl_synth_gen_explosion(float duration_sec) {
    return cadl_synth_gen_tone(4, 120.0f, 30.0f, duration_sec > 0.1f ? duration_sec : 0.45f, 0.01f, 0.4f, 420.0f, 0.85f);
}

int32_t cadl_synth_sample_count(void) { return g_cadl_sy.count; }
float cadl_synth_peak_amp(void) { return g_cadl_sy.peak; }
float cadl_synth_rms_amp(void) { return g_cadl_sy.rms; }

int32_t cadl_synth_write_wav(const char *path) {
    if (!path || g_cadl_sy.count <= 0) return 0;
    FILE *f = fopen(path, "wb");
    if (!f) return 0;
    uint32_t data_bytes = (uint32_t)g_cadl_sy.count * 2u;
    uint32_t riff_size = 36u + data_bytes;
    uint32_t fmt_size = 16u;
    uint16_t audio_fmt = 1u, channels = 1u, block_align = 2u, bps = 16u;
    uint32_t sr = CADL_SY_SR, byte_rate = CADL_SY_SR * 2u;

    fwrite("RIFF", 1, 4, f); fwrite(&riff_size, 4, 1, f); fwrite("WAVE", 1, 4, f);
    fwrite("fmt ", 1, 4, f); fwrite(&fmt_size, 4, 1, f);
    fwrite(&audio_fmt, 2, 1, f); fwrite(&channels, 2, 1, f);
    fwrite(&sr, 4, 1, f); fwrite(&byte_rate, 4, 1, f);
    fwrite(&block_align, 2, 1, f); fwrite(&bps, 2, 1, f);
    fwrite("data", 1, 4, f); fwrite(&data_bytes, 4, 1, f);
    fwrite(g_cadl_sy.pcm, 2, (size_t)g_cadl_sy.count, f);
    fclose(f);
    return 1;
}
