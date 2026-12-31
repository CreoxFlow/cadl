#version 330 core
in vec3 vWorldPos;
in vec3 vNormal;
in vec2 vUV;
in vec3 vInstColor;
in vec4 vFragPosLightSpace;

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
    // Edit this tint while demo_hot_shader_scene.cadl is running to see live <100ms GPU hot-reload!
    vec3 liveTint = vec3(1.0, 1.0, 1.0);

    vec3 N = normalize(vNormal);
    vec3 V = normalize(uCamPos - vWorldPos);
    vec3 L = normalize(-uLightDir);
    vec3 H = normalize(V + L);

    vec3 albedo = uAlbedo * vInstColor * liveTint;
    float rough = clamp(uRoughness, 0.05, 1.0);
    vec3 F0 = mix(vec3(0.04), albedo, uMetallic);
    vec3 F = F0 + (1.0 - F0) * pow(clamp(1.0 - max(dot(H, V), 0.0), 0.0, 1.0), 5.0);

    float NDF = distributionGGX(N, H, rough);
    float G = geometrySchlick(max(dot(N, V), 0.0), rough) * geometrySchlick(max(dot(N, L), 0.0), rough);
    vec3 spec = (NDF * G * F) / max(4.0 * max(dot(N, V), 0.0) * max(dot(N, L), 0.0), 0.001);

    vec3 kD = (vec3(1.0) - F) * (1.0 - uMetallic);
    float NdotL = max(dot(N, L), 0.0);
    float shadow = calcShadow(vFragPosLightSpace, N, L);

    vec3 radiance = uLightColor * uLightIntensity;
    vec3 direct = (kD * albedo / PI + spec) * radiance * NdotL * (1.0 - shadow);
    vec3 ambient = vec3(0.16, 0.20, 0.26) * albedo * uAO;
    vec3 color = ambient + direct + albedo * uEmissive;

    color = color / (color + vec3(1.0));
    color = pow(color, vec3(1.0 / 2.2));
    FragColor = vec4(color, 1.0);
}
