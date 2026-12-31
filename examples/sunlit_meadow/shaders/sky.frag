#version 330 core
in vec3 vDir;

uniform vec3 uZenith;
uniform vec3 uHorizon;
uniform vec3 uGround;
uniform vec3 uSunDir;
uniform float uSunIntensity;
uniform float uTime;
uniform float uDayHour;

out vec4 FragColor;

float hash31(vec3 p) {
    p = fract(p * 0.1031);
    p += dot(p, p.yzx + 33.33);
    return fract((p.x + p.y) * p.z);
}

float hash21(vec2 p) {
    p = fract(p * vec2(123.34, 456.21));
    p += dot(p, p + 45.32);
    return fract(p.x * p.y);
}

float noise2(vec2 p) {
    vec2 i = floor(p);
    vec2 f = fract(p);
    f = f * f * (3.0 - 2.0 * f);
    float a = hash21(i);
    float b = hash21(i + vec2(1.0, 0.0));
    float c = hash21(i + vec2(0.0, 1.0));
    float d = hash21(i + vec2(1.0, 1.0));
    return mix(mix(a, b, f.x), mix(c, d, f.x), f.y);
}

float fbm(vec2 p) {
    float v = 0.0;
    float a = 0.5;
    for (int i = 0; i < 4; i++) {
        v += a * noise2(p);
        p = p * 2.07 + vec2(13.1, 7.7);
        a *= 0.5;
    }
    return v;
}

void main() {
    vec3 d = normalize(vDir);
    vec3 sunDir = normalize(uSunDir);
    vec3 moonDir = -sunDir;

    float h = d.y;
    vec3 col = (h >= 0.0)
        ? mix(uHorizon, uZenith, pow(clamp(h, 0.0, 1.0), 0.52))
        : mix(uHorizon, uGround, clamp(-h * 2.4, 0.0, 1.0));

    // Dawn / sunset warm atmospheric scatter band near sun
    float sunElev = sunDir.y;
    float twilight = clamp(1.0 - abs(sunElev) * 3.2, 0.0, 1.0) * smoothstep(-0.22, 0.12, sunElev);
    float sunAlign = max(dot(d, sunDir), 0.0);
    col += vec3(1.0, 0.42, 0.18) * pow(sunAlign, 4.0) * (1.0 - clamp(h * 2.2, 0.0, 1.0)) * twilight * 0.65;

    // Daytime sun disc + Mie corona
    float dayVis = smoothstep(-0.08, 0.14, sunElev);
    float sunHalo = pow(sunAlign, 48.0) * 0.42 + pow(sunAlign, 6.0) * 0.08;
    float sunDisc = smoothstep(0.9982, 0.9994, sunAlign) * 2.2;
    col += vec3(1.0, 0.93, 0.78) * (sunHalo + sunDisc) * uSunIntensity * dayVis;

    // Nighttime moon disc (with subtle lunar maria) + silver halo
    float nightVis = smoothstep(0.08, -0.14, sunElev);
    float moonAlign = max(dot(d, moonDir), 0.0);
    float moonHalo = pow(moonAlign, 36.0) * 0.28 + pow(moonAlign, 6.0) * 0.06;
    float moonDisc = smoothstep(0.9986, 0.9993, moonAlign);
    float maria = 0.78 + 0.22 * noise2(d.xz * 42.0 + d.xy * 18.0);
    col += vec3(0.76, 0.84, 1.0) * moonHalo * nightVis;
    col += vec3(0.94, 0.96, 1.0) * moonDisc * maria * 1.35 * nightVis;

    // Multi-layer twinkling starfield above horizon at night
    if (h > 0.01 && nightVis > 0.02) {
        vec3 starGrid = floor(d * 210.0);
        float rnd = hash31(starGrid);
        if (rnd > 0.9935) {
            float twinkle = 0.62 + 0.38 * sin(uTime * (2.2 + fract(rnd * 97.0) * 4.5) + rnd * 628.0);
            float brightness = smoothstep(0.9935, 0.9996, rnd) * twinkle * smoothstep(0.01, 0.24, h);
            vec3 starTint = mix(vec3(0.78, 0.86, 1.0), vec3(1.0, 0.92, 0.78), fract(rnd * 53.0));
            col += starTint * brightness * 1.35 * nightVis;
        }
        // Subtle Milky Way dust band
        float band = exp(-pow(d.x * 0.65 + d.z * 0.55 - d.y * 0.35, 2.0) * 9.0);
        float dust = fbm(d.xz * 6.0 + vec2(2.3, 5.1));
        col += vec3(0.10, 0.14, 0.24) * band * dust * smoothstep(0.05, 0.35, h) * nightVis * 0.55;
    }

    // Soft drifting atmospheric clouds
    if (h > 0.03) {
        vec2 cloudUV = d.xz / (h + 0.18) * 1.35 + vec2(uTime * 0.014, uTime * 0.006);
        float c = fbm(cloudUV);
        float cloudMask = smoothstep(0.50, 0.76, c) * smoothstep(0.03, 0.22, h) * (1.0 - smoothstep(0.78, 0.98, h) * 0.35);
        vec3 dayCloud = mix(vec3(0.92, 0.95, 1.0), vec3(1.0, 0.72, 0.50), twilight);
        vec3 nightCloud = vec3(0.12, 0.16, 0.26);
        vec3 cloudCol = mix(nightCloud, dayCloud, dayVis);
        col = mix(col, cloudCol, cloudMask * 0.58);
    }

    // Soft filmic tone-map
    col = col / (col + vec3(1.0));
    col = pow(max(col, vec3(0.0)), vec3(1.0 / 2.2));
    FragColor = vec4(col, 1.0);
}
