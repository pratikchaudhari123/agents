// Dependency-free, client-side OOXML export. No customer data leaves this browser.
const utf8 = new TextEncoder();
const word = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main';
const office = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships';
const declaration = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>';
const table = Uint32Array.from({length:256},(_,n)=>{
 for(let i=0;i<8;i++)n=n&1?0xedb88320^(n>>>1):n>>>1;
 return n>>>0;
});
function crc32(bytes){
 let n=0xffffffff;
 for(const byte of bytes)n=table[(n^byte)&255]^(n>>>8);
 return (n^0xffffffff)>>>0;
}
function zip(parts){
 const entries=Object.entries(parts).map(([name,data])=>({name:utf8.encode(name),body:utf8.encode(data)}));
 const localSize=entries.reduce((a,e)=>a+30+e.name.length+e.body.length,0);
 const centralSize=entries.reduce((a,e)=>a+46+e.name.length,0);
 const result=new Uint8Array(localSize+centralSize+22), view=new DataView(result.buffer);
 const u16=(p,v)=>view.setUint16(p,v,true),u32=(p,v)=>view.setUint32(p,v,true);
 let p=0,c=localSize;
 for(const {name,body} of entries){
  const crc=crc32(body);
  u32(p,0x04034b50);u16(p+4,20);u16(p+6,0x0800);u16(p+12,33);
  u32(p+14,crc);u32(p+18,body.length);u32(p+22,body.length);u16(p+26,name.length);
  result.set(name,p+30);result.set(body,p+30+name.length);
  u32(c,0x02014b50);u16(c+4,20);u16(c+6,20);u16(c+8,0x0800);u16(c+14,33);
  u32(c+16,crc);u32(c+20,body.length);u32(c+24,body.length);u16(c+28,name.length);u32(c+42,p);
  result.set(name,c+46);
  p+=30+name.length+body.length;c+=46+name.length;
 }
 u32(c,0x06054b50);u16(c+8,entries.length);u16(c+10,entries.length);
 u32(c+12,centralSize);u32(c+16,localSize);
 return result;
}
const entities={'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&apos;'};
const xml=s=>String(s??'').replace(/[^\u0009\u000a\u000d\u0020-\ud7ff\ue000-\ufffd\u{10000}-\u{10ffff}]/gu,'').replace(/[&<>"']/g,c=>entities[c]);
const paragraph=(text,style='Normal')=>'<w:p><w:pPr><w:pStyle w:val="'+style+'"/></w:pPr><w:r>'+
 String(text??'').split(/\r\n|\r|\n/).map(line=>'<w:t xml:space="preserve">'+xml(line)+'</w:t>').join('<w:br/>')+'</w:r></w:p>';
const show=(x,blank='Not recorded')=>String(x??'').trim()?String(x):blank;
const style=(id,name,body,base='Normal')=>'<w:style w:type="paragraph" w:styleId="'+id+'"><w:name w:val="'+name+'"/>'+
 (id==='Normal'?'':'<w:basedOn w:val="'+base+'"/><w:next w:val="Normal"/>')+body+'</w:style>';
const rp=(size,opts='')=>'<w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:cs="Times New Roman" w:eastAsia="Times New Roman"/>'+opts+
 '<w:sz w:val="'+size+'"/><w:szCs w:val="'+size+'"/></w:rPr>';
const styles=declaration+'<w:styles xmlns:w="'+word+'">'+
 style('Normal','Normal','<w:pPr><w:spacing w:after="100" w:line="264" w:lineRule="auto"/></w:pPr>'+rp(24))+
 style('Title','Title','<w:pPr><w:keepNext/><w:spacing w:after="120"/></w:pPr>'+rp(36,'<w:b/>'))+
 style('Heading1','heading 1','<w:pPr><w:keepNext/><w:spacing w:before="260" w:after="100"/><w:outlineLvl w:val="0"/></w:pPr>'+rp(30,'<w:b/>'))+
 style('Item','Worksheet item','<w:pPr><w:keepNext/><w:spacing w:before="80" w:after="30"/></w:pPr>'+rp(24,'<w:b/>'))+
 style('Detail','Worksheet detail','<w:pPr><w:ind w:left="210"/><w:spacing w:after="100"/></w:pPr>'+rp(22))+
 style('Label','Confidentiality label','<w:pPr><w:keepNext/><w:spacing w:after="220"/></w:pPr>'+rp(20,'<w:b/>'))+'</w:styles>';

export function createIntakeDocx(draft,sections,workbook){
 if(!draft||!Array.isArray(sections)||!workbook)throw new TypeError('A validated worksheet, sections and workbook are required.');
 const selected=new Set(draft.industry??[]);
 const industries=(workbook.industries??[]).filter(item=>selected.has(item.n)).map(item=>item.title);
 const rows=[
  paragraph('Website Requirements Worksheet','Title'),
  paragraph('DIVYANTRATHIS TECHNOLOGY  |  PRIVATE CUSTOMER RECORD','Label'),
  paragraph('Customer and project','Heading1'),
  ...[['Business name',draft.business],['Project reference',draft.project],['Worksheet ID',draft.id],
   ['Meeting date',draft.meeting],['Next follow-up',draft.next],['Workbook version',draft.version??workbook.version],
   ['Industry worksheets',industries.join('; ')]].map(([label,value])=>paragraph(label+': '+show(value))),
  paragraph('Website page planner','Heading1')
 ];
 const pageRows=draft.pages??[];
 if(!pageRows.length)rows.push(paragraph('No pages recorded.'));
 for(const pg of pageRows){
  rows.push(paragraph(show(pg.name),'Item'),paragraph(
   show(pg.kind)+' | Quantity: '+show(pg.qty)+' | '+(pg.approved?'Agreed by client':'Not confirmed by client'),'Detail'));
 }
 for(const group of sections){
  rows.push(paragraph(group.title+' (p. '+group.page+')','Heading1'));
  for(const [i,item] of group.items.entries()){
   const a=draft.answers?.[group.page+':'+i]??{};
   rows.push(paragraph(item,'Item'),paragraph(
    'Status: '+show(a.state,'Not requested')+' | Owner: '+show(a.owner)+' | Due: '+show(a.due)+
    (a.note?'\nNotes: '+a.note:''),'Detail'));
  }
 }
 const M='application/vnd.openxmlformats-officedocument.wordprocessingml';
 const rel=(body)=>declaration+'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'+body+'</Relationships>';
 const relationship=(id,type,target)=>'<Relationship Id="'+id+'" Type="'+office+'/'+type+'" Target="'+target+'"/>';
 return zip({
  '[Content_Types].xml':declaration+'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'+
   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'+
   '<Default Extension="xml" ContentType="application/xml"/>'+
   '<Override PartName="/word/document.xml" ContentType="'+M+'.document.main+xml"/>'+
   '<Override PartName="/word/styles.xml" ContentType="'+M+'.styles+xml"/></Types>',
  '_rels/.rels':rel(relationship('rId1','officeDocument','word/document.xml')),
  'word/_rels/document.xml.rels':rel(relationship('rId1','styles','styles.xml')),
  'word/styles.xml':styles,
  'word/document.xml':declaration+'<w:document xmlns:w="'+word+'"><w:body>'+rows.join('')+
   '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr></w:body></w:document>'
 });
}
