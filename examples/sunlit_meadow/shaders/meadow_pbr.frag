#version 330 core
in vec3 vWorldPos;
in vec3 vNormal;
in vec2 vUV;
in vec3 vInstColor;
in vec4 vFragPosLightSpace;
in float vGrassHeight;

uniform vec3 uCamPos;
uniform vec3 uLightDir;
uniform vec3 uLightColor;
uniform float uLightIntensity;
uniform vec3 uAlbedo;
uniform float uMetallic;
uniform float uRoughness;
uniform float uAO;
uniform float uEmissive;
uniform sampler2D uShadowMap;
uniform int uUseShadows;
uniform vec3 uFogColor;
uniform float uDayHour;

out vec4 FragColor;

const float PI = 3.14159265359;

float distributionGGX(vec3 N, vec3 H, float r) {
    float a = r * r;
    float a2 = a * a;
    float NdotH = max(dot(N, H), 0.0);
    float d = (NdotH * NdotH * (a2 - 1.0) + 1.0);
    return a2 / max(PI * d * d, 0.0001);
}

float geometrySchlick(float NdotV, float r) {
    float k = ((r + 1.0) * (r + 1.0)) / 8.0;
    return NdotV / max(NdotV * (1.0 - k) + k, 0.0001);
}

float calcShadow(vec4 lsPos, vec3 N, vec3 L) {
    if (uUseShadows == 0) return 0.0;
    vec3 proj = lsPos.xyz / max(lsPos.w, 0.0001);
    proj = proj * 0.5 + 0.5;
    if (proj.z > 1.0 || proj.x < 0.0 || proj.x > 1.0 || proj.y < 0.0 || proj.y > 1.0) return 0.0;
    float bias = max(0.004 * (1.0 - dot(N, L)), 0.0008);
    vec2 texel = 1.0 / vec2(textureSize(uShadowMap, 0));
    float shadow = 0.0;
    for (int x = -1; x <= 1; x++) {
        for (int y = -1; y <= 1; y++) {
            float pcf = texture(uShadowMap, proj.xy + vec2(x, y) * texel).r;
            shadow += (proj.z - bias > pcf) ? 1.0 : 0.0;
        }
    }
    return shadow / 9.0;
}

void main() {
    vec3 N = normalize(vNormal);
    if (!gl_FrontFacing) N = -N;
    vec3 V = normalize(uCamPos - vWorldPos);
    vec3 L = normalize(-uLightDir);
    vec3 H = normalize(V + L);

    // Root-to-tip grass AO and sunlit tip warmth
    float bladeAO = mix(0.48, 1.08, vGrassHeight);
    vec3 albedo = uAlbedo * vInstColor * bladeAO;

    float rough = clamp(uRoughness, 0.06, 1.0);
    vec3 F0 = mix(vec3(0.04), albedo, uMetallic);
    vec3 F = F0 + (1.0 - F0) * pow(clamp(1.0 - max(dot(H, V), 0.0), 0.0, 1.0), 5.0);

    float NDF = distributionGGX(N, H, rough);
    float G = geometrySchlick(max(dot(N, V), 0.0), rough) * geometrySchlick(max(dot(N, L), 0.0), rough);
    vec3 spec = (NDF * G * F) / max(4.0 * max(dot(N, V), 0.0) * max(dot(N, L), 0.0), 0.001);

    vec3 kD = (vec3(1.0) - F) * (1.0 - uMetallic);
    float NdotL = max(dot(N, L), 0.0);
    float shadow = calcShadow(vFragPosLightSpace, N, L);

    // Subsurface grass backlit glow when looking toward the sun
    float backLight = pow(clamp(dot(V, -L), 0.0, 1.0), 3.0) * vGrassHeight * (1.0 - shadow) * 0.25;

    vec3 radiance = uLightColor * uLightIntensity;
    vec3 direct = (kD * albedo / PI + spec) * radiance * NdotL * (1.0 - shadow);
    vec3 translucency = albedo * radiance * backLight;

    // Sky-tinted hemisphere ambient light (adapts smoothly to day/night!)
    vec3 ambientSky = mix(vec3(0.05, 0.08, 0.14), vec3(0.24, 0.32, 0.42), clamp(uLightIntensity * 0.38, 0.0, 1.0));
    vec3 ambient = ambientSky * albedo * uAO;

    vec3 color = ambient + direct + translucency + uAlbedo * uEmissive;

    // Smooth atmospheric distance fog into sky horizon
    float dist = length(uCamPos - vWorldPos);
    float fogFactor = clamp(1.0 - exp(-pow(dist * 0.014, 2.0)), 0.0, 0.85);
    color = mix(color, uFogColor, fogFactor);

    // ACES-like filmic tone-map + gamma
    color = (color * (2.51 * color + 0.03)) / (color * (2.43 * color + 0.59) + 0.14);
    color = pow(clamp(color, 0.0, 1.0), vec3(1.0 / 2.2));
    FragColor = vec4(color, 1.0);
}
