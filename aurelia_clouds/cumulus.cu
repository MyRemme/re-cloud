// AURELIA   |   local weather solver   |   sm_75 default build
// Local x = east, y = depth, z = elevation, a unit = a projected pixel at the middle of the layer.
#define D __device__ __forceinline__
struct V {
    float x,y,z;
    D V():x(0),y(0),z(0){}
    D V(float i,float j,float k):x(i),y(j),z(k){}
    D V operator+(V b)const{return V(x+b.x,y+b.y,z+b.z);}
    D V operator-(V b)const{return V(x-b.x,y-b.y,z-b.z);}
    D V operator*(float f)const{return V(x*f,y*f,z*f);}
    D V operator*(V b)const{return V(x*b.x,y*b.y,z*b.z);}
};
D float mixf(float a,float b,float t){return fmaf(b-a,t,a);}
D float lim(float x){return fminf(1.0f,fmaxf(0.f,x));}
D float ease(float x){return x*x*(3.f-2.f*x);}
D float sm(float a,float b,float x){return ease(lim((x-a)/(b-a)));}
D float len(V a){return sqrtf(a.x*a.x+a.y*a.y+a.z*a.z);}
D V turn(V p){return V(.80f*p.y+.60f*p.z, -.80f*p.x+.36f*p.y-.48f*p.z, -.60f*p.x-.48f*p.y+.64f*p.z);}
D unsigned int scramble(unsigned int n){
    n^=n>>16; n*=0x7feb352du; n^=n>>15; n*=0x846ca68bu; n^=n>>16;return n;
}
D float h(unsigned int n){return float(scramble(n)>>8)*(1.f/16777216.f);}
D float val(V v){
    int a=__float2int_rd(v.x),b=__float2int_rd(v.y),c=__float2int_rd(v.z);
    float s=ease(v.x-a),t=ease(v.y-b),w=ease(v.z-c);
    unsigned int n=a+383u*b+152839u*c;
    float l=mixf(mixf(h(n),h(n+1),s),mixf(h(n+383),h(n+384),s),t);
    n+=152839u;
    float r=mixf(mixf(h(n),h(n+1),s),mixf(h(n+383),h(n+384),s),t);
    return mixf(l,r,w);
}
D float fractal(V v,int n,float rough){
    float x=0.f,k=1.f;
    for(int j=0;j<n;j++){
        x+=k*(val(v)-.5f); k*=rough; v=turn(v)*2.06f+V(.814f,5.72f,31.f);
    }
    return x;
}
D float worley(V p){
    V cell=V(floorf(p.x),floorf(p.y),floorf(p.z));
    V a=p-cell;float d0=3.5f;
    #pragma unroll
    for(int i=-1;i<=1;i++){
        #pragma unroll
        for(int j=-1;j<=1;j++){
            #pragma unroll
            for(int k=-1;k<=1;k++){
                unsigned int n=(int(cell.x)+i)+287u*(int(cell.y)+j)+94159u*(int(cell.z)+k);
                unsigned int t=scramble(n);
                V off=V(i+.11f+.78f*float(t&1023u)/1023.f,j+.11f+.78f*float((t>>10)&1023u)/1023.f,k+.11f+.78f*float((t>>20)&1023u)/1023.f);
                V q=a-off;
                d0=fminf(d0,q.x*q.x+q.y*q.y+q.z*q.z);
            }
        }
    }
    return sqrtf(d0);
}
struct Ball{float x,y,z,sx,sy,sz,unit,weight;};
D float distanceField(V q,const Ball* cloud,int count){
    float best=-1.e5f;
    for(int i=0;i<count;i++){
        Ball b=cloud[i];
        float dx=(q.x-b.x)*b.sx;
        if(fabsf(dx)>2.f)continue;
        float dz=(q.z-b.z)*b.sz;
        if(fabsf(dz)>2.f)continue;
        float dy=(q.y-b.y)*b.sy;
        float d=(1.f-sqrtf(dx*dx+dy*dy+dz*dz))*b.unit;
        float f=fmaxf(0.f,b.weight-fabsf(best-d));
        best=fmaxf(best,d)+.25f*f*f/b.weight;
    }
    return best;
}
D V pos(int i,int ny,int nz){
    int xy=i/nz;
    return V(xy/ny,xy%ny,i%nz);
}
extern "C" __global__ void probe(int off,int n,float* out){
    int i=off+blockIdx.x*blockDim.x+threadIdx.x;
    if(i<n)out[i]*=out[i];
}
D float sample(const float* f,V a,int nx,int ny,int nz);
struct Layer {float gain,frequency,phase;};
D V layer(V p,Layer l){return p*l.frequency+V(l.phase,-l.phase*.451f,l.phase*.832f);}
// Compact field samples fade with altitude and cross-wind erosion.
// The static specialization compiles away the entire weather path.
struct Region {
    float M[12],kind,amount,falloff,box,dx,dy;
    D float axis(int a,V v)const{
        return M[a]*v.x+M[a+1]*v.y+M[a+2]*v.z+M[a+3];
    }
};
struct Weather {
    float unit,ox,oy,oz,z0,invH,centerX,centerY;
    float dx,dy,stretch,shear,swirl,growth,fade,regions;
    float tx,ty,tz,turbulence;
    float response[6],curves[5][5];
    Region local[8];
    float custom[5][33];
    D float curve(int k,float z)const{
        if(curves[0][0]<0.f){
            float x=lim(z)*32.f;
            int b=min(31,int(x));
            return mixf(custom[k][b],custom[k][b+1],x-b);
        }
        float t=lim(z)*4.f;
        int a=min(3,int(t));
        return mixf(curves[k][a],curves[k][a+1],ease(t-a));
    }
};
template<bool motion>
D void solve(int off,int n,float* density,const Ball *cloud,int count,
    int nx,int ny,int nz,float sx,float sy,float sz,float pitch,float seed,float boil,float opacity,float erosion,
    const Layer *layers,int octaves,float rough,float shell,float band,float offset,float cutoff,const Weather* f){
    int i=off+blockIdx.x*blockDim.x+threadIdx.x;if(i>=n)return;
    V p=pos(i,ny,nz);
    V q=V(sx,sy,sz)+p*pitch;
    V advect,displace;
    float detail=1.f;
    if(motion){
        float z=(q.z-f->z0)*f->invH;
        float wind=f->curve(3,z);
        float size=fmaxf(.25f,f->curve(1,z));
        opacity*=f->curve(0,z)*f->fade;
        erosion*=f->curve(2,z);
        detail=f->curve(4,z);
        V loc=V(f->ox,f->oy,f->oz)+p*(pitch*f->unit);
        V dir(f->dx,f->dy,0.f);
        V rel(q.x-f->centerX,q.y-f->centerY,0.f);
        float along=rel.x*dir.x+rel.y*dir.y;
        displace=rel*(1.f/size-1.f)+dir*((f->stretch-1.f)*along/size-f->shear*(z-.5f)*wind);
        advect=V(f->tx,f->ty,f->tz)*wind;
        if(f->turbulence>0.f){
            V samplePos=q*.011f-advect*.013f;
            advect=advect+V(val(samplePos)-.5f,val(samplePos+V(7,19,2))-.5f,
                            val(samplePos+V(31,5,8))-.5f)*(24.f*f->turbulence);
        }
        for(int a=0;a<int(f->regions);a++){
            const Region& r=f->local[a];
            V u(r.axis(0,loc),r.axis(4,loc),r.axis(8,loc));
            float dist=r.box?fmaxf(fabsf(u.x),fmaxf(fabsf(u.y),fabsf(u.z))):len(u);
            if(dist>=1.f)continue;
            float weight=1.f-sm(1.f-r.falloff,1.f,dist);
            float amount=r.amount*weight;
            switch(int(r.kind)){
                case 0: opacity*=mixf(1.f,r.amount,weight);break;
                case 1: erosion*=mixf(1.f,r.amount,weight);break;
                case 2: {
                    V axis(r.dx,r.dy,0.f);
                    advect=advect+axis*(amount*(18.f+f->tx*dir.x+f->ty*dir.y));
                    displace=displace-axis*(amount*6.f*boil);
                    break;
                }
                case 3: opacity*=1.f-lim(amount);break;
                case 4: displace=displace-V(u.x,u.y,u.z)*(amount*42.f*boil);opacity*=1.f-lim(amount);break;
                case 5: detail*=mixf(1.f,r.amount,weight);break;
            }
        }
        if(opacity<.0001f){density[i]=0;return;}
        q=q+displace;
        advect=advect+V(-rel.y,rel.x,0.f)*(f->swirl*(z-.5f));
    }
    V v=q*(1.f/boil)+V(73.77f*seed,13.187f*seed,45.f*seed);
    // Advect in three independent directions before the union of updrafts.
    V domain=layer(motion?v-advect*f->response[0]:v,layers[0]);
    V shift=V(fractal(domain*.0184f,octaves,.54f*rough),fractal(domain*.016f+V(32,43,19),octaves,.554f*rough),fractal(domain*.018f+V(4,6,63),octaves,.532f*rough))*layers[0].gain;
    V delta=shift*(24.1f*boil);
    float field;
    float mask=1.f;
    if(count==0){
        V coord=p+(motion?delta+displace:delta)*(1.f/pitch);
        if(coord.x<0||coord.y<0||coord.z<0||coord.x>=nx-1||coord.y>=ny-1||coord.z>=nz-1){
            density[i]=0.f;return;
        }
        float sd=sample((const float*)cloud,coord,nx,ny,nz);
        field=(shell>0.f?shell-fabsf(sd):-sd)+offset;
        mask=1.f-sm(band*.67f,band*.99f,fabsf(sd));
        if(sd>band*.99f||(shell>0.f&&fabsf(sd)>band*.99f)){density[i]=0.f;return;}
    }else{field=distanceField(q+delta,cloud,count);}
    if(motion)field+=f->growth*boil;
    if(field<-cutoff){density[i]=0.f;return;}
    V w=v+shift*22.25f;
    V b=layer(motion?w-advect*f->response[2]:w,layers[2]);
    V c=layer(motion?w-advect*f->response[3]:w,layers[3]);
    V m=layer(motion?w-advect*f->response[5]:w,layers[5]);
    float wave=(.51f-worley(b*.0362f))*19.14f*layers[2].gain;
    wave+=(.54f-worley(turn(c)*.0941f))*10.15f*layers[3].gain;
    wave+=detail*((.53f-worley(m*.227f))*7.23f+(.516f-worley(turn(m)*.4325f))*3.821f)*layers[5].gain;
    float erode=detail*fractal(layer(motion?v-advect*f->response[4]:v,layers[4])*.1321f,octaves,.647f*rough)*layers[4].gain;
    float coarse=fractal(layer(motion?w-advect*f->response[1]:w,layers[1])*.039f,octaves,.568f*rough)*layers[1].gain;
    float d=field+boil*mask*(erosion*(wave+erode*7.74f)+coarse*7.677f+1.25f);
    float edge=sm(-.61f*boil,3.87f*boil,d);
    float veil=sm(-8.252f*boil,1.049f*boil,d);
    float vapour=opacity*(.406f*edge+.009f*veil)*lim(.873f+erode*.364f+coarse*.17f);
    // Smooth at the file boundary even for overscan bakes.
    float safe=fminf(fminf(p.x,nx-1-p.x),fminf(fminf(p.y,ny-1-p.y),fminf(p.z,nz-1-p.z)));
    vapour*=sm(.0f,5.f,safe);
    density[i]=vapour<.00016f?0.f:vapour;
}
extern "C" __global__ void puffs(int off,int n,float* density,const Ball *cloud,int count,
    int nx,int ny,int nz,float sx,float sy,float sz,float pitch,float seed,float boil,float opacity,float erosion,
    const Layer *layers,int octaves,float rough,float shell,float band,float offset,float cutoff){
    solve<false>(off,n,density,cloud,count,nx,ny,nz,sx,sy,sz,pitch,seed,boil,opacity,erosion,layers,octaves,rough,shell,band,offset,cutoff,nullptr);
}
extern "C" __global__ void weather_puffs(int off,int n,float* density,const Ball *cloud,int count,
    int nx,int ny,int nz,float sx,float sy,float sz,float pitch,float seed,float boil,float opacity,float erosion,
    const Layer *layers,int octaves,float rough,float shell,float band,float offset,float cutoff,const Weather* f){
    solve<true>(off,n,density,cloud,count,nx,ny,nz,sx,sy,sz,pitch,seed,boil,opacity,erosion,layers,octaves,rough,shell,band,offset,cutoff,f);
}
extern "C" __global__ void apply_mask(int off,int n,float* rho,const float* mask){
    int i=off+blockIdx.x*blockDim.x+threadIdx.x;
    if(i<n)rho[i]=fmaxf(0.f,rho[i]*mask[i]);
}
D float sample(const float* f,V a,int nx,int ny,int nz){
    int x=__float2int_rd(a.x),y=__float2int_rd(a.y),z=__float2int_rd(a.z);
    if(x<0||y<0||z<0||x>=nx-1||y>=ny-1||z>=nz-1)return .0f;
    int row=ny*nz;int b=x*row+y*nz+z;
    float u=a.x-x,v=a.y-y,w=a.z-z;
    float lo=mixf(mixf(f[b],f[b+1],w),mixf(f[b+nz],f[b+nz+1],w),v);b+=row;
    float hi=mixf(mixf(f[b],f[b+1],w),mixf(f[b+nz],f[b+nz+1],w),v);
    return mixf(lo,hi,u);
}
D float extinction(const float* density,V p,V dir,int nx,int ny,int nz,float pitch,int n){
    float sum=0.f,t=0.f,dt=fmaxf(1.06f,.809f*pitch);
    for(int k=0;k<n;k++){
        t+=dt;
        float f=sample(density,p+dir*((t-.36f*dt)/pitch),nx,ny,nz);
        sum+=dt*f;
        dt*=1.206f;
        if(sum>42.f)break;
    }
    return sum;
}
// Light field includes a sharp transmitted rim, broad energy from nearby scatter and a cooler sky lobe.
extern "C" __global__ void illuminate(int off,int n,const float* rho,float* sunlight,float* water,
    int nx,int ny,int nz,float sx,float sy,float sz,float pitch,float seed,float unit,float tint,float boost,float dx,float dy,float dz,
    float silver,float scatter,float trans,float sky,float bottom){
    int i=off+blockIdx.x*blockDim.x+threadIdx.x;if(i>=n)return;
    V p=pos(i,ny,nz);float d=rho[i];
    if(d==0.f){
        if(p.z<=0||p.y<=0||p.x<=0||p.x>=nx-1||p.y>=ny-1||p.z>=nz-1||
          (rho[i+1]+rho[i-1]+rho[i+nz]+rho[i-nz]+rho[i+ny*nz]+rho[i-ny*nz])<.0006f){
            sunlight[i]=0.f;water[i]=0.f;return;
        }
    }
    V q=V(sx,sy,sz)+p*pitch;
    V v=q*.013f+V(seed*2.57f,-seed*.3f,seed*.76f);
    V sun=V(dx,dy,dz);
    float beam=extinction(rho,p,sun,nx,ny,nz,pitch,20);
    float halo=extinction(rho,p,V(.78f*dx+.32f*dy,.78f*dy-.32f*dx,.78f*dz+.25f),nx,ny,nz,pitch,14);
    float up=extinction(rho,p,V(-.04f,.141f,.989f),nx,ny,nz,pitch,16);
    float air=extinction(rho,p,V(.119f,-.452f,.88f),nx,ny,nz,pitch,14);
    float rim=expf(-.696f*beam);
    float amber=expf(-.107f*beam);
    float puff=expf(-.176f*halo);
    float dome=expf(-.163f*up)+expf(-.084f*air);
    float inwards=expf(-.038f*(beam+halo+up));
    float stratus=fractal(v,4,.51f)*.135f;
    float bot=fminf(1.45f,fmaxf(.2f,1.f-(bottom-1.f)*lim(1.f-dome*.55f)*.45f));
    float hot=(.322f*silver*rim+(.168f*amber+.163f*puff)*scatter+.116f*sky*dome+.086f*trans*inwards)*bot;
    hot+=.051f*fractal(v*9.12f,3,.597f)*(.66f+.73f*dome);
    float dye=lim(.092f+tint*.843f+stratus+.072f*fractal(v*2.81f,3,.63f)+hot*boost);
    sunlight[i]=dye;
    water[i]=d/unit;
}
