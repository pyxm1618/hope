"""Build page 31's OFL signature subsets offline from the verified Long Cang TTF.
Usage: python backend/scripts/build_album_signature.py /path/to/LongCang-Regular.ttf
Requires fontTools + brotli. Does not read user names, receipts, or any live data.
"""
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
import json
from fontTools import subset
from fontTools.ttLib import TTFont
from build_folio_font_subset import ROOT, range_css

TARGET=ROOT/'backend/app/hope/static/j/assets/visual-c'
SRC_HASH='e5bf2c3f24ef2327c6f136d8f73e2f9dfdf44896fdbeb35a9515f44777bb91bc'
SRC_BLOB='363bb08696fe4d3827bd36d3d2fbc028d1205161'
# Widely used surnames, family forms of address and everyday given-name characters;
# not an allowlist of what people can enter. Uncovered names stay intact.
COMMON='赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜戚谢邹喻柏水窦章云苏潘葛范彭郎鲁韦昌马苗凤花方俞任袁柳唐罗高林梁宋肖刘徐董黄胡田郭邓曹曾龚薛杜傅丁卢汪戴叶贾陆程蔡姚邱石孟江洪侯康熊段夏常武温付闫申黎于欧阳司马上官南宫阿小大老妈妈爸爸爷奶姥姑姨叔舅哥哥姐姐弟妹好友朋友同学老师爱人亲家宝贝小朋友妈妈父亲母亲阿姨宁安一可心欣怡然然子梓轩宸晨辰宇轩涵雨晴雪峰洋航帆昊浩哲文武佳嘉乐悦杰博雅玉菲楠婷琳洁敏芳伟明平春秋海涛晓亮勇超思伊逸恺睿桐瑞清静婉丹红川淼森木森林山溪星月阳光昕璇瑶彤熙蕊玥瑾果桃麦禾米兔花'
def run(source):
    assert sha256(source.read_bytes()).hexdigest()==SRC_HASH,'unexpected source'
    fixed=json.loads((ROOT/'Docs/frozen-folio-font-manifest.json').read_text())
    scope=set(); core=set(map(ord,COMMON))|set(range(32,127))
    for face in fixed['files'][:2]:
        for val in face['unicode_range'].split(','):
            z=val.removeprefix('U+').split('-');scope.update(range(int(z[0],16),int(z[-1],16)+1))
    scope|=core
    faces=[]; css=[];font=TTFont(source);supported=set(font.getBestCmap())
    for label,cps in [('core',core),('extra',scope-core)]:
        f=TTFont(source,recalcTimestamp=False);op=subset.Options();op.name_IDs=['*'];op.name_languages=['*'];op.name_legacy=True;op.hinting=False
        cut=subset.Subsetter(options=op);cut.populate(unicodes=cps);cut.subset(f)
        labels={1:'Hope Album Signature',2:'Regular',3:'Hope Album Signature '+label+' 1',4:'Hope Album Signature Regular',6:'HopeAlbumSignature-Regular',16:'Hope Album Signature',17:'Regular',21:'Hope Album Signature',22:'Regular'}
        for rec in list(f['name'].names):
            if rec.nameID in labels:f['name'].setName(labels[rec.nameID],rec.nameID,rec.platformID,rec.platEncID,rec.langID)
        f.flavor='woff2';out=TARGET/('signature-'+label+'.woff2');f.save(out)
        cmap=set(TTFont(out).getBestCmap());r=range_css(cmap)
        faces.append(dict(file=out.name,bytes=out.stat().st_size,sha256=sha256(out.read_bytes()).hexdigest(),cmap_count=len(cmap),unicode_range=r))
        css.append('@font-face{font-family:"Hope Album Signature";font-style:normal;font-weight:400;font-display:swap;src:url(assets/visual-c/'+out.name+') format("woff2");unicode-range:'+r+'}')
    (ROOT/'Docs/album-signature-font.json').write_text(json.dumps(dict(upstream='https://github.com/google/fonts/tree/main/ofl/longcang',ttf_blob=SRC_BLOB,source_sha256=SRC_HASH,license='SIL OFL 1.1; distributed alongside the fonts as LongCang-OFL.txt',requested=len(scope),unsupported=''.join(chr(v) for v in sorted(scope-supported)),files=faces),indent=2,ensure_ascii=False)+'\n')
    sheet=ROOT/'backend/app/hope/static/j/visual-c.css';s=sheet.read_text()
    begin='/* BEGIN generated album signature fonts */';end='/* END generated album signature fonts */'
    if begin in s:s=s.split(begin,1)[0]+s.split(end,1)[1].lstrip('\n')
    sheet.write_text(begin+'\n'+'\n'.join(css)+'\n'+end+'\n'+s)
if __name__=='__main__':
    p=ArgumentParser();p.add_argument('source',type=Path);run(p.parse_args().source)
