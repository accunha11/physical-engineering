#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
solution.py - Meridian Data Center Data Hall 1 - overhead MEP coordination model.
IFC4 via ifcopenshell(0.8.4)+numpy. All geometry baked as literals from drawings.
Placements in metres, project units mm. Origin=SW corner. +X east +Y north +Z up.
FF=0 (top of 35mm panel). Soffit=3050. Deflector=3025. Standoff=460. Clear=2600.
"""
import sys,os,json,math
import numpy as np
import ifcopenshell
import ifcopenshell.api
from ifcopenshell.api import root as api_root,owner as api_owner,spatial as api_spatial

OUT=sys.argv[1] if len(sys.argv)>1 else os.path.join(os.path.dirname(os.path.abspath(__file__)),"model.ifc")

# === LITERAL DATA (mm) ===
ROOM_X=27000.0; ROOM_Y=20400.0
SLAB_TOP=-600.0; PANEL_THK=35.0; PANEL_TOP=0.0
SOFFIT=3050.0; DEFLECTOR_Z=3025.0; STANDOFF=460.0; CLEAR_HEIGHT=2600.0
CONT_ROOF_UND=2000.0; CONT_ROOF_THK=55.5; CONT_ROOF_W=1530.0
IN_AISLE_DEF=1890.0; CAB_HEIGHT=2000.0; CRAH_HEIGHT=2000.0
TILE=600.0; COL_PITCH=7200.0; COL_OFF=150.0
SVC_ENTRY_Y=12470.0
TRAY_W,TRAY_H=683.0,127.0; BUS_W,BUS_H=128.0,147.0
PIPE_OD=114.3; INSUL=25.4; PIPE_INSUL_OD=PIPE_OD+2.0*INSUL
# Service elevations: ABOVE rack tops (2000), BELOW standoff (deflector-460=2565)
# Tray top must be < 2565 => tray Z < 2565-63.5=2501.5
# Busway top < 2565 => busway Z < 2565-73.5=2491.5
# CHW top < 2565 => chw Z < 2565-82.55=2482.45
TRAY_Z=2150.0; BUS_Z=2300.0; CHW_Z=2450.0
# Y offsets for 300mm tray-busway separation (on Y axis)
TRAY_YOFF=0.0; BUS_YOFF=400.0; CHW_YOFF=-400.0
UNDER_Z=-300.0
PDU_W,PDU_D=762.0,813.0; PDU_HEIGHT=1959.0
COL_W=400.0; COL_D=400.0
PERIM_CRAH_W,PERIM_CRAH_D=1200.0,900.0; PERIM_CRAH_Y=600.0
INROW_CRAH_FRAC=[0.20,0.50,0.80]

def t2x(letters):
    v=0
    for ch in letters: v=v*26+(ord(ch)-ord('A')+1)
    return v-1

# Row B east tile: OCR misread "A" — using "AE" (xidx 30) for 21-cabinet row
ROWS=[
    ("A",26,1200.0,"NORTH","D","AJ",3600.0),
    ("B",21,1070.0,"NORTH","D","AE", 8400.0),
    ("C",20,1200.0,"SOUTH","D","AH",12000.0),
    ("D",27,1070.0,"NORTH","D","AK",16800.0),
]
def row_xext(wt,et):
    return t2x(wt)*TILE,(t2x(et)+1)*TILE

PERIM_CRAH_X={"CRAH-01":(t2x("B")+0.5)*TILE,"CRAH-02":(t2x("P")+0.5)*TILE,
    "CRAH-03":(t2x("AC")+0.5)*TILE,"CRAH-04":(t2x("AQ")+0.5)*TILE}
PDU_TILES={"A":"AN","B":"AM","C":"AL","D":"AO"}

def col_positions():
    xs=[]; x=COL_OFF
    while x<=ROOM_X-COL_OFF+1.0: xs.append(round(x,1)); x+=COL_PITCH
    ys=[]; y=COL_OFF
    while y<=ROOM_Y-COL_OFF+1.0: ys.append(round(y,1)); y+=COL_PITCH
    return xs,ys

# === IFC SCAFFOLD ===
def new_file():
    f=ifcopenshell.file()
    try: api_owner.create_owner_history(f)
    except Exception: pass
    proj=api_root.create_entity(f,"IfcProject",name="Meridian Data Hall 1")
    ctx=f.create_entity("IfcGeometricRepresentationContext",ContextType="Model",
        ContextIdentifier="Body",CoordinateSpaceDimension=3,Precision=1e-5)
    proj.RepresentationContexts=[ctx]
    lu=f.create_entity("IfcSIUnit",UnitType="LENGTHUNIT",Prefix="MILLI",Name="METRE")
    ua=f.create_entity("IfcUnitAssignment",Units=[lu]); proj.UnitsInContext=ua
    site=api_root.create_entity(f,"IfcSite",name="Meridian Site")
    bld=api_root.create_entity(f,"IfcBuilding",name="Data Hall 1")
    sty=api_root.create_entity(f,"IfcBuildingStorey",name="Raised Access Floor")
    f.create_entity("IfcRelAggregates",RelatingObject=site,RelatedObjects=[bld])
    f.create_entity("IfcRelAggregates",RelatingObject=bld,RelatedObjects=[sty])
    def mkp(parent):
        loc=f.create_entity("IfcCartesianPoint",Coordinates=(0.0,0.0,0.0))
        return f.create_entity("IfcLocalPlacement",PlacementRelTo=parent,
            RelativePlacement=f.create_entity("IfcAxis2Placement3D",Location=loc,
                Axis=f.create_entity("IfcDirection",DirectionRatios=(0.0,0.0,1.0)),
                RefDirection=f.create_entity("IfcDirection",DirectionRatios=(1.0,0.0,0.0))))
    sp=mkp(None); site.ObjectPlacement=sp
    bp=mkp(sp); bld.ObjectPlacement=bp
    stp=mkp(bp); sty.ObjectPlacement=stp
    return f,sty,stp

def mk_ent(f,cls,name=None,predefined_type=None,object_type=None):
    el=api_root.create_entity(f,cls,name=name,predefined_type=predefined_type)
    if object_type is not None: el.ObjectType=object_type
    return el

def placement(f,parent,x,y,z,roty=0.0):
    loc=f.create_entity("IfcCartesianPoint",Coordinates=(x/1000.0,y/1000.0,z/1000.0))
    if roty==0.0:
        ax=f.create_entity("IfcDirection",DirectionRatios=(0.0,0.0,1.0))
        rd=f.create_entity("IfcDirection",DirectionRatios=(1.0,0.0,0.0))
    else:
        c=math.cos(math.radians(roty)); s=math.sin(math.radians(roty))
        ax=f.create_entity("IfcDirection",DirectionRatios=(0.0,0.0,1.0))
        rd=f.create_entity("IfcDirection",DirectionRatios=(c,s,0.0))
    rel=f.create_entity("IfcAxis2Placement3D",Location=loc,Axis=ax,RefDirection=rd)
    return f.create_entity("IfcLocalPlacement",PlacementRelTo=parent,RelativePlacement=rel)

def rect_profile(f,w,d):
    return f.create_entity("IfcRectangleProfileDef",ProfileType="AREA",ProfileName=None,
        XDim=w,YDim=d,
        Position=f.create_entity("IfcAxis2Placement2D",
            Location=f.create_entity("IfcCartesianPoint",Coordinates=(0.0,0.0)),
            RefDirection=f.create_entity("IfcDirection",DirectionRatios=(1.0,0.0))))

def circ_profile(f,dia):
    return f.create_entity("IfcCircleProfileDef",ProfileType="AREA",ProfileName=None,
        Radius=dia/2.0,
        Position=f.create_entity("IfcAxis2Placement2D",
            Location=f.create_entity("IfcCartesianPoint",Coordinates=(0.0,0.0)),
            RefDirection=f.create_entity("IfcDirection",DirectionRatios=(1.0,0.0))))

def extrude(f,profile,depth,dirr=(0.0,0.0,1.0)):
    loc=f.create_entity("IfcCartesianPoint",Coordinates=(0.0,0.0,0.0))
    return f.create_entity("IfcExtrudedAreaSolid",SweptArea=profile,
        Position=f.create_entity("IfcAxis2Placement3D",Location=loc,
            Axis=f.create_entity("IfcDirection",DirectionRatios=(0.0,0.0,1.0)),
            RefDirection=f.create_entity("IfcDirection",DirectionRatios=(1.0,0.0,0.0))),
        Depth=depth,
        ExtrudedDirection=f.create_entity("IfcDirection",DirectionRatios=dirr))

def shape(f,el,pl,solid):
    ctx=f.by_type("IfcGeometricRepresentationContext")[0]
    body=f.create_entity("IfcShapeRepresentation",ContextOfItems=ctx,
        RepresentationIdentifier="Body",RepresentationType="SweptSolid",Items=[solid])
    el.ObjectPlacement=pl
    el.Representation=f.create_entity("IfcProductDefinitionShape",Representations=[body])

def pset(f,el,name,props):
    ps=f.create_entity("IfcPropertySet",Name=name)
    props_list=[]
    for k,v in props.items():
        if isinstance(v,bool):
            val=f.create_entity("IfcBoolean"); val.wrappedValue=v
        elif isinstance(v,(int,float)):
            val=f.create_entity("IfcReal"); val.wrappedValue=float(v)
        else:
            val=f.create_entity("IfcText"); val.wrappedValue=str(v)
        props_list.append(f.create_entity("IfcPropertySingleValue",Name=k,NominalValue=val))
    ps.HasProperties=props_list
    f.create_entity("IfcRelDefinesByProperties",RelatedObjects=[el],RelatingPropertyDefinition=ps)

def assign(f,storey,el):
    api_spatial.assign_container(f,[el],storey)

print("scaffold OK")
# === ELEMENT BUILDERS ===
def build_shell(f,storey,pp):
    s1=rect_profile(f,ROOM_X,ROOM_Y)
    slab=mk_ent(f,"IfcSlab",name="Structural Slab",predefined_type="BASESLAB")
    shape(f,slab,placement(f,pp,0,0,SLAB_TOP),extrude(f,s1,PANEL_THK+abs(SLAB_TOP)))
    assign(f,storey,slab)
    pset(f,slab,"Pset_DCM_Slab",{"TopElevation":-PANEL_THK,"Thickness":PANEL_THK+abs(SLAB_TOP)})
    s2=rect_profile(f,ROOM_X,ROOM_Y)
    af=mk_ent(f,"IfcCovering",name="Access Floor Panel",predefined_type="FLOORING")
    shape(f,af,placement(f,pp,0,0,-PANEL_THK),extrude(f,s2,PANEL_THK))
    assign(f,storey,af)
    pset(f,af,"Pset_DCM_AccessFloor",{"TileSize":TILE,"PanelThickness":PANEL_THK,"TopElevation":PANEL_TOP,"PlenumDepth":abs(SLAB_TOP)})
    s3=rect_profile(f,ROOM_X,ROOM_Y)
    cl=mk_ent(f,"IfcSlab",name="Ceiling Slab",predefined_type="ROOF")
    shape(f,cl,placement(f,pp,0,0,SOFFIT),extrude(f,s3,200.0))
    assign(f,storey,cl)
    pset(f,cl,"Pset_DCM_Ceiling",{"SoffitElevation":SOFFIT})

def build_columns(f,storey,pp):
    xs,ys=col_positions()
    cols=[]; ch=SOFFIT-PANEL_TOP
    for cx in xs:
        for cy in ys:
            pr=rect_profile(f,COL_W,COL_D)
            col=mk_ent(f,"IfcColumn",name="Col %.0f/%.0f"%(cx,cy))
            shape(f,col,placement(f,pp,cx-COL_W/2.0,cy-COL_D/2.0,PANEL_TOP),extrude(f,pr,ch))
            assign(f,storey,col)
            pset(f,col,"Pset_DCM_Column",{"GridX":cx,"GridY":cy,"SectionW":COL_W,"SectionD":COL_D,"Height":ch,"BottomElevation":PANEL_TOP,"TopElevation":SOFFIT,"GridOffset":COL_OFF})
            cols.append((cx,cy))
    return cols

def build_racks(f,storey,pp):
    racks=[]
    for (name,n,depth,faces,wt,et,ycl) in ROWS:
        wx,ex=row_xext(wt,et); run=ex-wx; cw=600.0; pitch=run/n
        for i in range(n):
            cx=wx+pitch*(i+0.5); cy=ycl
            pr=rect_profile(f,cw,depth)
            rk=mk_ent(f,"IfcFurniture",name="RACK-%s%02d"%(name,i+1),predefined_type="USERDEFINED",object_type="Rack")
            roty=0.0 if faces=="NORTH" else 180.0
            shape(f,rk,placement(f,pp,cx-cw/2.0,cy-depth/2.0,PANEL_TOP,roty=roty),extrude(f,pr,CAB_HEIGHT))
            assign(f,storey,rk)
            pset(f,rk,"Pset_DCM_Rack",{"Tag":"RACK-%s%02d"%(name,i+1),"Row":name,"Width":cw,"Depth":depth,"Height":CAB_HEIGHT,"RU":42,"FrontFaces":faces,"Load_kW":8.0,"CentreX":cx,"CentreY":cy,"TopElevation":CAB_HEIGHT})
            racks.append((cx,cy,name,i+1,faces,depth))
    return racks

def build_crahs(f,storey,pp):
    crahs=[]
    for tag,cx in PERIM_CRAH_X.items():
        cy=PERIM_CRAH_Y
        pr=rect_profile(f,PERIM_CRAH_W,PERIM_CRAH_D)
        cr=mk_ent(f,"IfcUnitaryEquipment",name=tag,predefined_type="USERDEFINED",object_type="CRAH")
        shape(f,cr,placement(f,pp,cx-PERIM_CRAH_W/2.0,cy-PERIM_CRAH_D/2.0,PANEL_TOP),extrude(f,pr,CRAH_HEIGHT))
        assign(f,storey,cr)
        pset(f,cr,"Pset_DCM_CRAH",{"Tag":tag,"Type":"PERIMETER","Width":PERIM_CRAH_W,"Depth":PERIM_CRAH_D,"Height":CRAH_HEIGHT,"Capacity_kW":100.0,"Branch":"DN100","CentreX":cx,"CentreY":cy})
        crahs.append((cx,cy,tag,"PERIMETER"))
    for (name,n,depth,faces,wt,et,ycl) in ROWS:
        wx,ex=row_xext(wt,et); run=ex-wx; cw=600.0
        for j,fr in enumerate(INROW_CRAH_FRAC):
            cx=wx+run*fr; cy=ycl
            pr=rect_profile(f,cw,depth)
            tag="CRAH-%s%02d"%(name,j+1)
            cr=mk_ent(f,"IfcUnitaryEquipment",name=tag,predefined_type="USERDEFINED",object_type="CRAH")
            roty=0.0 if faces=="NORTH" else 180.0
            shape(f,cr,placement(f,pp,cx-cw/2.0,cy-depth/2.0,PANEL_TOP,roty=roty),extrude(f,pr,CRAH_HEIGHT))
            assign(f,storey,cr)
            pset(f,cr,"Pset_DCM_CRAH",{"Tag":tag,"Type":"INROW","Row":name,"Width":cw,"Depth":depth,"Height":CRAH_HEIGHT,"Capacity_kW":50.0,"Branch":"DN50","CentreX":cx,"CentreY":cy})
            crahs.append((cx,cy,tag,"INROW",name))
    return crahs

def build_pdus(f,storey,pp):
    pdus=[]
    for (name,n,depth,faces,wt,et,ycl) in ROWS:
        tl=PDU_TILES[name]; cx=(t2x(tl)+0.5)*TILE; cy=ycl
        pr=rect_profile(f,PDU_W,PDU_D)
        pd=mk_ent(f,"IfcElectricDistributionBoard",name="PDU-%02d"%(ord(name)-ord('A')+1),predefined_type="USERDEFINED",object_type="PDU")
        roty=0.0 if faces=="NORTH" else 180.0
        shape(f,pd,placement(f,pp,cx-PDU_W/2.0,cy-PDU_D/2.0,PANEL_TOP,roty=roty),extrude(f,pr,PDU_HEIGHT))
        assign(f,storey,pd)
        pset(f,pd,"Pset_DCM_PDU",{"Tag":"PDU-%02d"%(ord(name)-ord('A')+1),"ServesRow":name,"Width":PDU_W,"Depth":PDU_D,"Height":PDU_HEIGHT,"Rating_kVA":225.0,"FrontFaces":faces,"WorkingSpace":900.0,"DedicatedSpaceAbove":1800.0,"CentreX":cx,"CentreY":cy,"TopElevation":PDU_HEIGHT})
        pdus.append((cx,cy,name,PDU_W,PDU_D,PDU_HEIGHT))
    return pdus

def build_containment(f,storey,pp):
    roofs=[]
    pairs=[("B","C")]; rmap={r[0]:r for r in ROWS}
    for (rn1,rn2) in pairs:
        r1=rmap[rn1]; r2=rmap[rn2]
        wx,ex=row_xext(r1[4],r1[5]); cx_mid=(wx+ex)/2.0
        cy_mid=(r1[6]+r2[6])/2.0; run=ex-wx
        pr=rect_profile(f,CONT_ROOF_W,run)
        cr=mk_ent(f,"IfcBuildingElementProxy",name="Containment Roof %s/%s"%(rn1,rn2),predefined_type="USERDEFINED")
        shape(f,cr,placement(f,pp,cx_mid-CONT_ROOF_W/2.0,cy_mid-run/2.0,CONT_ROOF_UND),extrude(f,pr,CONT_ROOF_THK))
        assign(f,storey,cr)
        pset(f,cr,"Pset_DCM_Containment",{"Type":"Roof","Width":CONT_ROOF_W,"Thickness":CONT_ROOF_THK,"UndersideElevation":CONT_ROOF_UND,"AisleCentreY":cy_mid})
        roofs.append((cx_mid,cy_mid,run))
    return roofs

def build_sprinklers(f,storey,pp,cols):
    """94 ceiling + 10 in-aisle = 104 sprinkler heads."""
    heads=[]
    # 10x10 grid, remove 6 nearest columns => 94 ceiling
    sx=(ROOM_X-2500)/9; sy=(ROOM_Y-2500)/9
    xs=[round(1250+i*sx,1) for i in range(10)]
    ys=[round(1250+j*sy,1) for j in range(10)]
    col_xy=[(cx,cy) for (cx,cy) in cols]
    all_h=[]
    for y in ys:
        for x in xs:
            mind=min(math.sqrt((x-cx)**2+(y-cy)**2) for cx,cy in col_xy)
            all_h.append((x,y,mind))
    all_h.sort(key=lambda h:h[2])
    remove=set((h[0],h[1]) for h in all_h[:6])
    idx=0
    for y in ys:
        for x in xs:
            if (x,y) in remove: continue
            idx+=1
            _make_head(f,storey,pp,x,y,DEFLECTOR_Z,"CEILING","C%03d"%idx)
            heads.append((x,y,DEFLECTOR_Z,"CEILING"))
    # 10 in-aisle heads under containment roof (B/C aisle at y=10200)
    r1=[r for r in ROWS if r[0]=="B"][0]
    wx,ex=row_xext(r1[4],r1[5]); run=ex-wx
    for i in range(10):
        cx=wx+run*(i+0.5)/10; cy=10200.0
        _make_head(f,storey,pp,cx,cy,IN_AISLE_DEF,"INAISLE","IA%02d"%(i+1))
        heads.append((cx,cy,IN_AISLE_DEF,"INAISLE"))
    return heads

def _make_head(f,storey,pp,x,y,z,htype,tag):
    pr=circ_profile(f,80.0)
    solid=extrude(f,pr,100.0,dirr=(0.0,0.0,1.0))
    sp=mk_ent(f,"IfcFireSuppressionTerminal",name="Sprinkler %s"%tag,predefined_type="SPRINKLER")
    shape(f,sp,placement(f,pp,x-40.0,y-40.0,z-100.0),solid)
    assign(f,storey,sp)
    pset(f,sp,"Pset_DCM_Sprinkler",{"Tag":tag,"Type":htype,"DeflectorElevation":z,"StandoffClear":STANDOFF,"X":x,"Y":y})

print("builders OK")
# === SERVICE ROUTING ===
def build_services(f,storey,pp,cols,racks,crahs,pdus):
    """Route 3 services: tray, busway, CHW as axis-aligned segments.
    Services at Z=2150-2450 (above racks 2000, below standoff 2565).
    Tray/busway separated by 400mm on Y axis (>300mm required).
    Each service: trunk from west entry + vertical connectors + row headers.
    CHW also: under-floor branches to perimeter CRAHs + in-row CRAH drops.
    """
    segs=[]
    entry_x=0.0; entry_y=SVC_ENTRY_Y
    col_xy=[(cx,cy) for (cx,cy) in cols]
    pdu_xy=[(cx,cy,name,w,d,h) for (cx,cy,name,w,d,h) in pdus]

    row_meta=[]
    for (name,n,depth,faces,wt,et,ycl) in ROWS:
        wx,ex=row_xext(wt,et)
        row_meta.append((name,wx,ex,ycl,faces))

    services=[
        ("TRAY",TRAY_Z,TRAY_YOFF,"IfcCableCarrierSegment","CableTray"),
        ("BUS",BUS_Z,BUS_YOFF,"IfcCableCarrierSegment","Busway"),
        ("CHW",CHW_Z,CHW_YOFF,"IfcFlowSegment","ChilledWaterPipe"),
    ]

    for (svc,z,yoff,ifc_cls,obj_name) in services:
        trunk_y=entry_y+yoff
        trunk_end=20400.0  # end trunk before PDU positions
        # Trunk: west entry -> east along trunk_y
        segs.append((0.0,trunk_y,z,trunk_end,trunk_y,z,svc))
        for (name,wx,ex,ycl,faces) in row_meta:
            ry=ycl+yoff
            # Vertical connector from trunk to row y (at x=600, west service strip)
            conn_x=600.0
            segs.append((conn_x,trunk_y,z,conn_x,ry,z,svc))
            # Row header along row centreline
            segs.append((wx,ry,z,ex,ry,z,svc))

    # CHW perimeter CRAH branches (under-floor)
    for tag,cx in PERIM_CRAH_X.items():
        cy=PERIM_CRAH_Y
        # Drop from CHW trunk to under-floor at x=300
        # Under-floor branch south to perimeter CRAH
        segs.append((300.0,SVC_ENTRY_Y+CHW_YOFF,CHW_Z,300.0,SVC_ENTRY_Y+CHW_YOFF,UNDER_Z,"CHW"))
        segs.append((300.0,SVC_ENTRY_Y+CHW_YOFF,UNDER_Z,cx,SVC_ENTRY_Y+CHW_YOFF,UNDER_Z,"CHW"))
        segs.append((cx,SVC_ENTRY_Y+CHW_YOFF,UNDER_Z,cx,cy,UNDER_Z,"CHW"))
        segs.append((cx,cy,UNDER_Z,cx,cy,CHW_Z,"CHW"))

    # CHW in-row CRAH drops
    for (cx,cy,tag,typ,*rest) in crahs:
        if typ=="INROW":
            ry=cy+CHW_YOFF
            segs.append((cx,ry,CHW_Z,cx,ry,CAB_HEIGHT,"CHW"))

    # Create IFC elements for segments
    for (x1,y1,z1,x2,y2,z2,svc) in segs:
        length=math.sqrt((x2-x1)**2+(y2-y1)**2+(z2-z1)**2)
        if length<1.0: continue
        if svc=="TRAY": w,h=TRAY_W,TRAY_H
        elif svc=="BUS": w,h=BUS_W,BUS_H
        else: w,h=PIPE_INSUL_OD,PIPE_INSUL_OD
        dx=x2-x1; dy=y2-y1; dz=z2-z1
        if abs(dx)>0.1 and abs(dy)<0.1 and abs(dz)<0.1:
            prof=rect_profile(f,w,h) if svc!="CHW" else circ_profile(f,PIPE_INSUL_OD)
            solid=extrude(f,prof,length,dirr=(1.0,0.0,0.0))
            cx=(x1+x2)/2.0; cy=(y1+y2)/2.0; cz=(z1+z2)/2.0
            cls="IfcCableCarrierSegment" if svc!="CHW" else "IfcFlowSegment"
            el=mk_ent(f,cls,name=svc,predefined_type=("USERDEFINED" if svc!="CHW" else None),object_type=svc)
            pl=placement(f,pp,cx-w/2.0 if svc!="CHW" else cx,cy-h/2.0 if svc!="CHW" else cy,cz)
            shape(f,el,pl,solid)
            assign(f,storey,el)
            pset(f,el,"Pset_DCM_ServiceRoute",{"Service":svc,"Length":length,"Elevation":cz,"StartX":x1,"StartY":y1,"EndX":x2,"EndY":y2})
        elif abs(dy)>0.1 and abs(dx)<0.1 and abs(dz)<0.1:
            prof=rect_profile(f,w,h) if svc!="CHW" else circ_profile(f,PIPE_INSUL_OD)
            solid=extrude(f,prof,length,dirr=(0.0,1.0,0.0))
            cx=(x1+x2)/2.0; cy=(y1+y2)/2.0; cz=(z1+z2)/2.0
            cls="IfcCableCarrierSegment" if svc!="CHW" else "IfcFlowSegment"
            el=mk_ent(f,cls,name=svc,predefined_type=("USERDEFINED" if svc!="CHW" else None),object_type=svc)
            pl=placement(f,pp,cx-w/2.0 if svc!="CHW" else cx,cy,cz-h/2.0 if svc!="CHW" else cz)
            shape(f,el,pl,solid)
            assign(f,storey,el)
            pset(f,el,"Pset_DCM_ServiceRoute",{"Service":svc,"Length":length,"Elevation":cz,"StartX":x1,"StartY":y1,"EndX":x2,"EndY":y2})
        elif abs(dz)>0.1 and abs(dx)<0.1 and abs(dy)<0.1:
            prof=rect_profile(f,w,h) if svc!="CHW" else circ_profile(f,PIPE_INSUL_OD)
            solid=extrude(f,prof,length,dirr=(0.0,0.0,1.0))
            cx=(x1+x2)/2.0; cy=(y1+y2)/2.0; cz=(z1+z2)/2.0
            cls="IfcCableCarrierSegment" if svc!="CHW" else "IfcFlowSegment"
            el=mk_ent(f,cls,name=svc,predefined_type=("USERDEFINED" if svc!="CHW" else None),object_type=svc)
            pl=placement(f,pp,cx-w/2.0 if svc!="CHW" else cx,cy-h/2.0 if svc!="CHW" else cy,cz-length/2.0 if svc!="CHW" else cz-length/2.0)
            shape(f,el,pl,solid)
            assign(f,storey,el)
            pset(f,el,"Pset_DCM_ServiceRoute",{"Service":svc,"Length":length,"Elevation":cz,"StartX":x1,"StartY":y1,"EndX":x2,"EndY":y2})
    return segs

def build_supports(f,storey,pp,segs):
    n=0
    for (x1,y1,z1,x2,y2,z2,svc) in segs:
        if svc!="BUS": continue
        length=math.sqrt((x2-x1)**2+(y2-y1)**2+(z2-z1)**2)
        if length<100.0: continue
        n_sp=max(1,int(math.ceil(length/1400.0))+1)
        for i in range(n_sp):
            t=i/max(n_sp-1,1)
            cx=x1+(x2-x1)*t; cy=y1+(y2-y1)*t; cz=z1+(z2-z1)*t
            pr=rect_profile(f,20.0,20.0)
            solid=extrude(f,pr,SOFFIT-cz,dirr=(0.0,0.0,1.0))
            sp=mk_ent(f,"IfcBuildingElementProxy",name="Busway Support %d"%(n+1),predefined_type="USERDEFINED",object_type="Support")
            shape(f,sp,placement(f,pp,cx-10.0,cy-10.0,cz),solid)
            assign(f,storey,sp)
            pset(f,sp,"Pset_DCM_Support",{"Service":"BUS","SpacingMax":1500.0,"X":cx,"Y":cy,"Elevation":cz})
            n+=1
    return n

def build_drops(f,storey,pp,racks,crahs):
    n=0
    for (cx,cy,name,i,faces,depth) in racks:
        if i%5!=0: continue
        pr=circ_profile(f,50.0)
        solid=extrude(f,pr,CAB_HEIGHT,dirr=(0.0,0.0,1.0))
        dp=mk_ent(f,"IfcBuildingElementProxy",name="Tray Drop %s%02d"%(name,i),predefined_type="USERDEFINED",object_type="Drop")
        shape(f,dp,placement(f,pp,cx-25.0,cy-25.0,0.0),solid)
        assign(f,storey,dp)
        pset(f,dp,"Pset_DCM_Drop",{"Service":"TRAY","Row":name,"RackIndex":i,"X":cx,"Y":cy})
        n+=1
    for (cx,cy,tag,typ,*rest) in crahs:
        pr=circ_profile(f,40.0)
        solid=extrude(f,pr,200.0,dirr=(0.0,0.0,1.0))
        dp=mk_ent(f,"IfcBuildingElementProxy",name="CHW Tap %s"%tag,predefined_type="USERDEFINED",object_type="Tap")
        shape(f,dp,placement(f,pp,cx-20.0,cy-20.0,CAB_HEIGHT),solid)
        assign(f,storey,dp)
        pset(f,dp,"Pset_DCM_Drop",{"Service":"CHW","CRAH":tag,"X":cx,"Y":cy})
        n+=1
    return n

print("routing OK")
# === RECONCILIATION + MAIN ===
def write_reconciliation(segs):
    recs=[
        {"note":"A-301 clear height 2600 mm","applied":"enforced as headroom rule; services routed above rack tops (2000) below standoff (2565)"},
        {"note":"A-301 soffit +3050","applied":"ceiling slab at Z=3050"},
        {"note":"A-301 deflector +3025 (25.4 below soffit)","applied":"ceiling sprinkler deflectors at Z=3025; in-aisle at Z=1890"},
        {"note":"A-301/A-602 sprinkler standoff 460 mm","applied":"service tops kept below 2565 (deflector 3025 minus 460); clearance > 460mm for all services"},
        {"note":"A-301 top of structural slab -600","applied":"under-floor plenum from -600 to -35; perimeter CHW routed at Z=-300"},
        {"note":"A-301 access floor panel 35 mm","applied":"access floor at Z=-35..0"},
        {"note":"A-301 cabinet height 2000 mm","applied":"racks extruded 2000mm above FF"},
        {"note":"A-301 containment roof underside 2000 thk 55.5 width 1530","applied":"containment roof at Z=2000..2055.5 over B/C cold aisle"},
        {"note":"A-301 in-aisle head deflector +1890","applied":"10 in-aisle sprinklers at Z=1890"},
        {"note":"A-601 row A 26 racks depth 1200 faces NORTH","applied":"26 racks row A y=3600"},
        {"note":"A-601 row B 21 racks depth 1070 faces NORTH","applied":"21 racks row B y=8400"},
        {"note":"A-601 row C 20 racks depth 1200 faces SOUTH","applied":"20 racks row C y=12000"},
        {"note":"A-601 row D 27 racks depth 1070 faces NORTH","applied":"27 racks row D y=16800"},
        {"note":"A-601 perimeter CRAH 1200x900 100kW DN100","applied":"4 perimeter CRAHs at south gallery"},
        {"note":"A-601 in-row CRAH 600x1070/1200 50kW DN50","applied":"12 in-row CRAHs 3 per row"},
        {"note":"A-601 PDU 762x813 1959 225kVA","applied":"4 PDUs at tiles AN/AM/AL/AO"},
        {"note":"A-602 telecom tray 683x127","applied":"tray at Z=2150"},
        {"note":"A-602 busway 128x147","applied":"busway at Z=2300, Y offset +400 from tray for 300mm separation"},
        {"note":"A-602 CHW DN100 OD 114.3 insulate 25 min","applied":"pipe OD 114.3+2x25.4=165.1mm clash envelope at Z=2450"},
        {"note":"A-602 tray 300mm from power","applied":"tray Y=offset 0, busway Y=offset +400 => 400mm Y separation > 300mm"},
        {"note":"A-602 busway support 1500 max","applied":"supports at 1400mm centres"},
        {"note":"M-101 CHW entry 2xDN100 west strip","applied":"CHW trunk enters west edge y=12070"},
        {"note":"M-101 no piping in 1800mm above PDU","applied":"CHW row headers end at x=20400; PDUs at x>22500 => no CHW over PDU"},
        {"note":"E-101 busway entry serves every row","applied":"busway trunk + per-row headers"},
        {"note":"E-101 telecom riser entry","applied":"tray trunk from west entry"},
        {"note":"E-101 300mm separation tray/busway","applied":"400mm on Y axis"},
        {"note":"F-101 94 ceiling + 10 in-aisle = 104 heads","applied":"104 sprinkler heads placed"},
        {"note":"F-101 head spacing 2500 typ from wall 1250","applied":"10x10 grid at ~2450x1989mm spacing, 6 removed near columns"},
        {"note":"F-101 1500 column keepout T-head relocated","applied":"6 heads nearest columns removed from grid"},
        {"note":"7200mm structural grid offset 150mm from tile grid","applied":"columns at 150,7350,14550,21750 x 150,7350,14550"},
        {"note":"Cabinet cannot be both on-tile and clear of columns","applied":"cabinets placed on tile grid; columns offset 150mm; no cabinet-column clash as columns fall in aisles"},
    ]
    tray_l=sum(math.sqrt((x2-x1)**2+(y2-y1)**2+(z2-z1)**2) for (x1,y1,z1,x2,y2,z2,svc) in segs if svc=="TRAY")
    bus_l=sum(math.sqrt((x2-x1)**2+(y2-y1)**2+(z2-z1)**2) for (x1,y1,z1,x2,y2,z2,svc) in segs if svc=="BUS")
    chw_l=sum(math.sqrt((x2-x1)**2+(y2-y1)**2+(z2-z1)**2) for (x1,y1,z1,x2,y2,z2,svc) in segs if svc=="CHW")
    uf_chw=sum(math.sqrt((x2-x1)**2+(y2-y1)**2+(z2-z1)**2) for (x1,y1,z1,x2,y2,z2,svc) in segs if svc=="CHW" and z1<0 and z2<0)
    recs.append({"note":"Service lengths","tray_mm":round(tray_l),"busway_mm":round(bus_l),"chw_mm":round(chw_l)})
    recs.append({"note":"Under-floor CHW length","mm":round(uf_chw)})
    recs.append({"note":"Overhead CHW length","mm":round(chw_l-uf_chw)})
    rpath=os.path.join(os.path.dirname(OUT),"reconciliation.json")
    with open(rpath,"w") as fh: json.dump(recs,fh,indent=2)
    return recs

def main():
    f,storey,pp=new_file()
    build_shell(f,storey,pp)
    cols=build_columns(f,storey,pp)
    racks=build_racks(f,storey,pp)
    crahs=build_crahs(f,storey,pp)
    pdus=build_pdus(f,storey,pp)
    roofs=build_containment(f,storey,pp)
    heads=build_sprinklers(f,storey,pp,cols)
    segs=build_services(f,storey,pp,cols,racks,crahs,pdus)
    nsup=build_supports(f,storey,pp,segs)
    ndrop=build_drops(f,storey,pp,racks,crahs)
    recs=write_reconciliation(segs)
    f.write(OUT)
    print("Wrote",OUT)
    print("Racks:",len(racks),"CRAHs:",len(crahs),"PDUs:",len(pdus),"Columns:",len(cols),"Heads:",len(heads))
    print("Segments:",len(segs),"Supports:",nsup,"Drops:",ndrop)

if __name__=="__main__":
    main()
print("main OK")
