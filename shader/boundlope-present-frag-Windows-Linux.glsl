#version 430 core
// BoundLopeGL present pass -- Windows/Linux (GL 4.3 compute backend)
in vec2 uv;
uniform sampler2D src;
out vec4 o;
void main(){o=vec4(texture(src,uv).rgb,1.0);}
