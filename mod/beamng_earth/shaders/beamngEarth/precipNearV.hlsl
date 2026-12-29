//*****************************************************************************
// BeamNG.Earth: the precipitation vertex shader with a near fade (weather phase B). The stock precipV.hlsl fades the
// drops only far away (fadeStartEnd); a drop passing right in front of the camera was drawn at full opacity, a big
// soft blob (the "blob drops" of the broker shots). Here a drop also fades out from NEAR_END to NEAR_START metres of
// view depth: the clip position's w, so what the drop's size on the screen is divided by, at any place in the picture.
// Only the alpha: the drops are blended by it (source alpha, inverse source alpha), a darker colour would show.
// The range outside comes from the largest drop (a square of twice its dropSize, 0.14 m): at any depth its share of the
// view times its opacity stays under 0.5 % (mod/tests/test_weather.lua).
// A new file under a new ShaderData name (bngEarthPrecipNearShader, weather.lua): no stock file is overridden.
//*****************************************************************************

#include "shaders/beamngEarth/precip.h.hlsl"

#ifdef BNE_CABIN_RAIN
#define NEAR_START 2.5
#define NEAR_END 4.0
#else
#define NEAR_START 1.2
#define NEAR_END 3.2
#endif

// The engine's vertex is position, colour, texture coordinate, and Vulkan hands them out in that order: a struct without
// the colour gets it as its texture coordinate. The colour itself is not filled in (random): never use it.
struct Vert
{
    float3 position : POSITION;
    float4 unset    : COLOR;
    float2 texCoord : TEXCOORD0;
};

Conn main(Vert In)
{
    Conn Out;

    Out.position = mul(modelview, float4(In.position, 1));
    Out.texCoord = In.texCoord;
    Out.color = float4(ambient.r, ambient.g, ambient.b, 1);

    float distance = length(cameraPos - In.position);
    if (fadeStartEnd.x < fadeStartEnd.y) {
        Out.color.a = abs(clamp((distance - fadeStartEnd.x) / (fadeStartEnd.y - fadeStartEnd.x), 0, 1) - 1);
    }
    Out.color.a *= saturate((Out.position.w - NEAR_START) / (NEAR_END - NEAR_START));

    return Out;
}
