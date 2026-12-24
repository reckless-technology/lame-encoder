// Load the built library as a program that uses it would, with no header of LAME's, encode one second of a generated
// tone, and check that the result is a run of valid MPEG-1 Layer III frames of the right length.
//
// This program is free software; you can redistribute it and/or modify it under the terms of the GNU Library General
// Public License as published by the Free Software Foundation; either version 2 of the License, or (at your option) any
// later version (see COPYING).
//
// Usage: smoke LIBRARY [truncated|half-length]     the second argument plants a fault that the checks must catch

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#include <windows.h>
#else
#include <dlfcn.h>
#endif

#define SAMPLE_RATE       44100
#define BIT_RATE          192
#define SAMPLES_PER_FRAME 1152
#define OUTPUT_CAPACITY   (SAMPLE_RATE * 2)
#define CHECK(condition, message)                      \
    do                                                 \
    {                                                  \
        if (!(condition))                              \
        {                                              \
            fprintf(stderr, "smoke: %s\n", (message)); \
            exit(1);                                   \
        }                                              \
    } while (0)

typedef void Encoder;

static void *library;

static void find(void *function, const char *name)
{
#ifdef _WIN32
    FARPROC address = GetProcAddress((HMODULE)library, name);
#else
    void *address = dlsym(library, name);
#endif
    CHECK(address != NULL, name);
    memcpy(function, &address, sizeof(address));
}

int main(int argc, char **argv)
{
    CHECK(argc >= 2, "usage: smoke LIBRARY [truncated|half-length]");
    const char *fault = argc > 2 ? argv[2] : "";
#ifdef _WIN32
    library = (void *)LoadLibraryA(argv[1]);
#else
    library = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
#endif
    CHECK(library != NULL, "the library does not load");

    Encoder *(*init)(void);
    int (*set_in_samplerate)(Encoder *, int);
    int (*set_out_samplerate)(Encoder *, int);
    int (*set_num_channels)(Encoder *, int);
    int (*set_brate)(Encoder *, int);
    int (*set_vbr)(Encoder *, int);
    int (*set_quality)(Encoder *, int);
    int (*init_params)(Encoder *);
    int (*encode)(Encoder *, const double *, const double *, int, unsigned char *, int);
    int (*flush)(Encoder *, unsigned char *, int);
    int (*encoder_delay)(const Encoder *);
    int (*encoder_padding)(const Encoder *);
    size_t (*lametag_frame)(const Encoder *, unsigned char *, size_t);
    const char *(*version)(void);
    int (*close_encoder)(Encoder *);
    find((void *)&init, "lame_init");
    find((void *)&set_in_samplerate, "lame_set_in_samplerate");
    find((void *)&set_out_samplerate, "lame_set_out_samplerate");
    find((void *)&set_num_channels, "lame_set_num_channels");
    find((void *)&set_brate, "lame_set_brate");
    find((void *)&set_vbr, "lame_set_VBR");
    find((void *)&set_quality, "lame_set_quality");
    find((void *)&init_params, "lame_init_params");
    find((void *)&encode, "lame_encode_buffer_ieee_double");
    find((void *)&flush, "lame_encode_flush");
    find((void *)&encoder_delay, "lame_get_encoder_delay");
    find((void *)&encoder_padding, "lame_get_encoder_padding");
    find((void *)&lametag_frame, "lame_get_lametag_frame");
    find((void *)&version, "get_lame_version");
    find((void *)&close_encoder, "lame_close");

    static double left[SAMPLE_RATE];
    static double right[SAMPLE_RATE];
    for (int index = 0; index < SAMPLE_RATE; index++)
    {
        const double phase = 2.0 * 3.14159265358979323846 * index / SAMPLE_RATE;
        left[index]        = 0.5 * sin(440.0 * phase);
        right[index]       = 0.5 * sin(660.0 * phase);
    }
    const int samples = strcmp(fault, "half-length") == 0 ? SAMPLE_RATE / 2 : SAMPLE_RATE;

    Encoder *encoder = init();
    CHECK(encoder != NULL, "lame_init failed");
    set_in_samplerate(encoder, SAMPLE_RATE);
    set_out_samplerate(encoder, SAMPLE_RATE);
    set_num_channels(encoder, 2);
    set_vbr(encoder, 0);
    set_brate(encoder, BIT_RATE);
    set_quality(encoder, 2);
    CHECK(init_params(encoder) >= 0, "lame_init_params failed");

    static unsigned char output[OUTPUT_CAPACITY];
    int                  size = encode(encoder, left, right, samples, output, OUTPUT_CAPACITY);
    CHECK(size >= 0, "encoding failed");
    const int flushed = flush(encoder, output + size, OUTPUT_CAPACITY - size);
    CHECK(flushed >= 0, "the flush failed");
    size += flushed;
    // The first frame is a placeholder for the LAME tag, which is written over it when the stream is finished.
    unsigned char tag[2880];
    const size_t  tag_size = lametag_frame(encoder, tag, sizeof(tag));
    CHECK(tag_size > 0 && tag_size <= sizeof(tag) && tag_size <= (size_t)size, "no LAME tag frame");
    memcpy(output, tag, tag_size);
    if (strcmp(fault, "truncated") == 0)
    {
        size -= 10;
    }

    static const int bit_rates[16]   = {0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0};
    static const int sample_rates[4] = {44100, 48000, 32000, 0};
    int              frames          = 0;
    int              offset          = 0;
    while (offset < size)
    {
        CHECK(offset + 4 <= size, "a partial frame header ends the stream");
        const unsigned char *header = output + offset;
        CHECK(header[0] == 0xff && (header[1] & 0xfe) == 0xfa, "not an MPEG-1 Layer III frame header");
        const int bit_rate    = bit_rates[header[2] >> 4];
        const int sample_rate = sample_rates[(header[2] >> 2) & 3];
        CHECK(bit_rate > 0 && sample_rate == SAMPLE_RATE, "a frame's bit rate or sample rate is wrong");
        const int length = 144000 * bit_rate / sample_rate + ((header[2] >> 1) & 1);
        CHECK(offset + length <= size, "the last frame is cut short");
        offset += length;
        frames++;
    }
    CHECK(tag_size > 40 && memcmp(output + 36, "Info", 4) == 0, "the first frame is not the LAME tag");

    // Every frame after the tag holds 1152 samples: the encoder's delay, one second of signal and the padding.
    const int delay   = encoder_delay(encoder);
    const int padding = encoder_padding(encoder);
    CHECK(delay > 0 && padding >= 0 && padding < 2 * SAMPLES_PER_FRAME, "implausible delay or padding");
    if ((frames - 1) * SAMPLES_PER_FRAME != delay + SAMPLE_RATE + padding)
    {
        fprintf(stderr, "smoke: wrong length: %d audio frames for delay %d and padding %d\n", frames - 1, delay,
                padding);
        return 1;
    }
    printf("smoke: LAME %s, %d audio frames and the tag, %d bytes, delay %d, padding %d\n", version(), frames - 1, size,
           delay, padding);
    close_encoder(encoder);
    return 0;
}
