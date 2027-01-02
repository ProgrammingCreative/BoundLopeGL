#version 410 core
// BoundLopeGL present pass -- macOS (GL 4.1 fragment backend)
in vec2 uv;
uniform sampler2D src;
out vec4 o;
void main(){o=vec4(texture(src,uv).rgb,1.0);}
