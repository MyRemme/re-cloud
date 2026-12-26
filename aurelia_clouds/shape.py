import random, numpy as np
from math import sin,cos,pi,sqrt
W,H,F=1672,941,1900.0
def detailed(lst,seed,boil,local=False):
    rng=random.Random(round(seed*87991))
    u=rng.uniform
    puffs=[]
    def ball(p,a,b,c):
        unit=(a*b*c)**(1/3)
        puffs.append([*p,1/a,1/b,1/c,unit,max(2.,min(18.,.146*unit))])
    for U,V,A,B,C,Z in lst:
        center=np.array([(U-W*.5)*(1.+Z/F),Z,(H*.5-V)*(1.+Z/F)],float)
        if local: center=np.array([U,V,A]);A,B,C=B,Z,C
        ball(center,A,C,B)
        if B<23:continue
        for i in range(min(23,int(A*.103+5))):
            # Stagger the rising thermal cells. Smaller heads cluster along the upper silhouette.
            th=u(-.28,pi+.31)
            face=u(-1.,.3)
            v=np.array([cos(th)*sqrt(1-face**2)*A,face*C,sin(th)*sqrt(1-face**2)*B])
            pt=center+v*u(.63,.934)
            s=min(B*.316,A*.286,C*.467)*u(.619,1.476)
            ball(pt,s*u(.85,1.43),s*u(.88,1.33),s*u(.83,1.354))
            if i%3!=0 and s>13:
                v=np.array([u(-.8,.8)*s,u(-.67,.5)*s,u(.39,1.047)*s])
                ball(pt+v,s*.524,s*.467,s*.551)
    return np.array(puffs,dtype=np.float32)
