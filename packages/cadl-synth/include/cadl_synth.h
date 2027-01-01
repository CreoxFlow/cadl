/* CADL Official Package: cadl-synth
 * Procedural audio DSP (sine/square/saw/triangle/noise, ADSR, low-pass filter,
 * laser/footstep/explosion presets) with RIFF/WAVE export for cadl-assets.
 */
#ifndef CADL_SYNTH_H
#define CADL_SYNTH_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Waveforms: 0=SINE, 1=SQUARE, 2=SAW, 3=TRIANGLE, 4=NOISE */
void    cadl_synth_seed(uint32_t seed);
int32_t cadl_synth_gen_tone(int32_t wave, float freq_start, float freq_end,
                            float duration_sec, float attack, float decay,
                            float lpf_cutoff, float gain);
int32_t cadl_synth_gen_laser(float base_freq, float jitter);
int32_t cadl_synth_gen_footstep(float jitter);
int32_t cadl_synth_gen_explosion(float duration_sec);

int32_t cadl_synth_sample_count(void);
float   cadl_synth_peak_amp(void);
float   cadl_synth_rms_amp(void);
int32_t cadl_synth_write_wav(const char *path);

#ifdef __cplusplus
}
#endif

#ifndef CADL_SYNTH_NO_IMPL
#include "../src/cadl_synth_core.c"
#endif

#endif /* CADL_SYNTH_H */
