//*****************************************************************************
// BeamNG.Earth: the precipitation pixel shader: the drop's texture times the vertex colour, as the game's precipP.hlsl
// (which does not compile when a ShaderData names it, see precip.h.hlsl).
//*****************************************************************************

#include "shaders/beamngEarth/precip.h.hlsl"

float4 main(Conn In) : SV_Target
{
    return tex2D(diffuseMap, In.texCoord) * In.color;
}
