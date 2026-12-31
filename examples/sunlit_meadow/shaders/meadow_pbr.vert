#version 330 core
layout(location = 0) in vec3 aPos;
layout(location = 1) in vec3 aNormal;
layout(location = 2) in vec2 aTexCoord;
layout(location = 3) in vec4 aInstCol0;
layout(location = 4) in vec4 aInstCol1;
layout(location = 5) in vec4 aInstCol2;
layout(location = 6) in vec4 aInstCol3;
layout(location = 7) in vec3 aInstColor;

uniform mat4 uViewProj;
uniform mat4 uLightSpace;
uniform mat4 uModel;
uniform int uUseInstancing;
uniform float uTime;
uniform float uWindStrength;

out vec3 vWorldPos;
out vec3 vNormal;
out vec2 vUV;
out vec3 vInstColor;
out vec4 vFragPosLightSpace;
out float vGrassHeight;

void main() {
    mat4 M = (uUseInstancing != 0) ? mat4(aInstCol0, aInstCol1, aInstCol2, aInstCol3) : uModel;
    vec4 wp = M * vec4(aPos, 1.0);

    // GPU wind sway for instanced grass blades & wildflowers (root pinned at aPos.y == 0)
    vGrassHeight = (uUseInstancing != 0) ? clamp(aTexCoord.y, 0.0, 1.0) : 1.0;
    if (uUseInstancing != 0 && aPos.y > 0.001) {
        float bend = vGrassHeight * vGrassHeight;
        float gust = sin(uTime * 2.1 + wp.x * 0.32 + wp.z * 0.24) * 0.65
                   + cos(uTime * 3.7 - wp.x * 0.55 + wp.z * 0.41) * 0.35;
        float sway = gust * uWindStrength * bend;
        wp.x += sway;
        wp.z += sway * 0.45;
        wp.y -= abs(sway) * 0.14;
    }

    vWorldPos = wp.xyz;
    vNormal = normalize(mat3(M) * aNormal);
    vUV = aTexCoord;
    vInstColor = (uUseInstancing != 0) ? aInstColor : vec3(1.0);
    vFragPosLightSpace = uLightSpace * wp;
    gl_Position = uViewProj * wp;
}
