#version 430 core
// BoundLopeGL present pass -- Windows/Linux (GL 4.3 compute backend)
out vec2 uv;
void main(){
    vec2 p=vec2(float((gl_VertexID<<1)&2),float(gl_VertexID&2));
    uv=p;
    gl_Position=vec4(p*2.0-1.0,0.0,1.0);
}
