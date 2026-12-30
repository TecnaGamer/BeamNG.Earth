//*****************************************************************************
// BeamNG.Earth: what our precipitation shaders share. In place of the game's shaders/common/precip.h.hlsl, which no
// ShaderData can use as it is (tried in the game, native Linux, Vulkan, 2026-12-29):
// - it uses uniform_sampler2D without including shaders/common/hlsl.h: "HLSL requires a type specifier";
// - its position between the shaders is a POSITION, not an SV_Position: it compiles, but no drop is drawn.
// The constants are the engine's, by name (Precipitation: $modelView, $fadeStartEnd, $cameraPos, $ambient; any case).
//*****************************************************************************
#ifndef BNE_PRECIP_H_HLSL
#define BNE_PRECIP_H_HLSL

#include "shaders/common/hlsl.h"

uniform_sampler2D(diffuseMap, 0);

struct Conn
{
    float4 position : SV_Position;
    float2 texCoord : TEXCOORD0;
    float4 color    : COLOR;
};

cbuffer perDraw : register(b0)
{
    uniform float4x4 modelview;
    uniform float2 fadeStartEnd;
    uniform float3 cameraPos;
    uniform float3 ambient;
};

#endif //BNE_PRECIP_H_HLSL
