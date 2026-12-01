"""Localize axis-aligned matrix evidence from source pixels and independently matched headers."""
from collections import defaultdict
from io import BytesIO
import re
import subprocess

from decisions import clean, model
from protocol.contracts import iou
from review_identifier_boxes import read_words

DARK=[255 if level<150 else 0 for level in range(256)]


def line_groups(mask):
    width,height=mask.size
    data=mask.tobytes()
    long_run=re.compile(rb"\xff{"+str(max(18,width//5)).encode()+rb",}")
    groups=defaultdict(list)
    for offset in range(height):
        for run in long_run.finditer(data[offset*width:(offset+1)*width]):
            groups[(run.start(),run.end()-1)].append(offset)
    for extent,positions in groups.items():
        current=[positions[0]]
        clusters=[current]
        for position in positions[1:]:
            if position-current[-1]>2:
                current=[]
                clusters.append(current)
            current.append(position)
        # Thick bands generally are text, background, or a filled region, not a grid line.
        yield extent,[round(sum(group)/len(group)) for group in clusters if len(group)<=5]


def candidate_grids(image,expected_rows,expected_cols):
    from PIL import Image
    mask=image.convert("L").point(DARK)
    horizontal=list(line_groups(mask))
    vertical=list(line_groups(mask.transpose(getattr(Image,"Transpose",Image).TRANSPOSE)))
    width,height=mask.size
    def close(given,expected):
        return all(abs(a-b)<=3 for a,b in zip(given,expected))
    grids=[]
    for (left,right),ys in horizontal:
        if len(ys)!=expected_rows+1 or min(b-a for a,b in zip(ys,ys[1:]))<height*.025:
            continue
        for (top,bottom),xs in vertical:
            if len(xs)!=expected_cols+1 or not close((top,bottom),(ys[0],ys[-1])) or not close((left,right),(xs[0],xs[-1])):
                continue
            if min(b-a for a,b in zip(xs,xs[1:]))<width*.025:
                continue
            grid=([x/width for x in xs],[y/height for y in ys])
            if not any(close([x*width for x in grid[0]],[x*width for x in old[0]])
                       and close([y*height for y in grid[1]],[y*height for y in old[1]]) for old in grids):
                grids.append(grid)
    return grids


def box_matrix(grid):
    xs,ys=grid
    return [[[x1,y1,x2,y2] for x1,x2 in zip(xs,xs[1:])] for y1,y2 in zip(ys,ys[1:])]


def locate(labels,words,edges,in_corridor,axis,transform):
    slots=[]
    for label in labels:
        wanted=transform(label["value"])
        if not wanted:
            return None
        eligible=[i for text,x,y in words if transform(text)==wanted and in_corridor(x,y)
                  for i,(a,b) in enumerate(zip(edges,edges[1:])) if a<(x,y)[axis]<b]
        if len(eligible)!=1:
            return None
        slots.append(eligible[0])
    return slots if len(set(slots))==len(slots) else None


def match_headers(table,grid,words,secondary=()):
    xs,ys=grid
    col_space=min(b-a for a,b in zip(xs,xs[1:]))
    row_space=min(b-a for a,b in zip(ys,ys[1:]))
    row_args=ys,lambda x,y:xs[0]-.55*col_space<x<xs[0],1,clean
    col_args=xs,lambda x,y:ys[0]-.42*row_space<y<ys[0],0,model
    row_ids=locate(table["rows"],words,*row_args) or locate(table["rows"],secondary,*row_args)
    col_ids=locate(table["columns"],words,*col_args) or locate(table["columns"],secondary,*col_args)
    return (row_ids,col_ids) if row_ids is not None and col_ids is not None else None


def ocr_words(image,width,height):
    try:
        lines=read_words(image)
    except (OSError,ValueError,subprocess.SubprocessError):
        return []
    return [(value,(x+r)/(2*width),(y+b)/(2*height))
            for words in lines.values() for value,(x,y,r,b) in words]


def crop_headers(source,grid):
    from PIL import Image,ImageOps
    words=[]
    xs,ys=grid
    if max(len(xs),len(ys))>9:
        return words
    xpad=.54*min(b-a for a,b in zip(xs,xs[1:]))
    ypad=.41*min(b-a for a,b in zip(ys,ys[1:]))
    bands=([(max(0,xs[0]-xpad),a,xs[0]-.003,b) for a,b in zip(ys,ys[1:])]
           +[(a,max(0,ys[0]-ypad),b,ys[0]-.003) for a,b in zip(xs,xs[1:])])
    with Image.open(BytesIO(source)) as original:
        for x1,y1,x2,y2 in bands:
            coords=round(x1*original.width),round(y1*original.height),round(x2*original.width),round(y2*original.height)
            roi=original.crop(coords).convert("L")
            roi=ImageOps.autocontrast(roi).resize((roi.width*2,roi.height*2))
            buf=BytesIO()
            roi.save(buf,format="PNG")
            try:
                result=subprocess.run(["tesseract","stdin","stdout","-l","eng","--psm","7",
                    "-c","tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_."],
                    input=buf.getvalue(),capture_output=True,check=True,timeout=3).stdout.decode().strip()
            except (OSError,ValueError,subprocess.SubprocessError):
                return []
            if result and "\n" not in result:
                words.append((result,(x1+x2)/2,(y1+y2)/2))
    return words


def unverified(table, boxes):
    # Pixel lines may exist in a model fixture without printed headings. Use the already
    # reported boxes only if every visible cell agrees with the independently detected grid.
    return all(cell["bbox"] is not None and iou(cell["bbox"],position)>=.8
               for row,places in zip(table["cells"],boxes) for cell,position in zip(row,places))


def reconcile_page(page,source,event):
    matrices=[t for t in page["tables"] if t["kind"]=="matrix"]
    if not matrices:
        return
    candidates=defaultdict(list)
    words=[]
    try:
        from PIL import Image
        with Image.open(BytesIO(source)) as image:
            if image.width*image.height>6_000_000:
                raise ValueError("Source exceeds grid scan limit")
            words=ocr_words(source,image.width,image.height)
            for table in matrices:
                key=len(table["rows"]),len(table["columns"])
                if key not in candidates:
                    candidates[key]=candidate_grids(image,*key)
    except (ImportError,OSError,ValueError):
        pass
    records=[]
    for index,table in enumerate(matrices):
        matched=[]
        original=[[cell["bbox"] for cell in row] for row in table["cells"]]
        for grid in candidates[(len(table["rows"]),len(table["columns"]))]:
            xs,ys=grid
            if table["bbox"] is not None and iou(table["bbox"],[xs[0],ys[0],xs[-1],ys[-1]])<.4:
                continue
            boxes=box_matrix(grid)
            if headers:=match_headers(table,grid,words):
                ri,ci=headers
                matched.append(("verified_grid_and_headers",[[boxes[i][j] for j in ci] for i in ri]))
            elif hints:=match_headers(table,grid,words,crop_headers(source,grid)):
                ri,ci=hints
                matched.append(("verified_grid_and_headers",[[boxes[i][j] for j in ci] for i in ri]))
            elif unverified(table,boxes):
                matched.append(("source_grid_agrees_with_model_boxes",original))
        if len(matched)==1:
            status,boxes=matched[0]
        else:
            status="source_page_only"
            boxes=[[None for _ in row] for row in table["cells"]]
        for row,positions in zip(table["cells"],boxes):
            for cell,position in zip(row,positions):
                cell["bbox"]=position
        records.append(dict(table=index,status=status,original=original,final=boxes))
    event["matrix_localization"]=records
