import {el} from '../dom.js';
import {artifacts,fields,trials} from '../booth-state.js';
import {input,percent,submit,select} from '../inputs.js';
import {status} from '../widgets.js';
import {tag} from './status-tag.js';


export function trialSheet(sheet) {
  const proposed = el('div',{class:'dials'},Object.entries(fields).map(([key,label]) => {
    const moved = sheet.changed_fields.includes(key);
    return el('div',{class:'dial'+(moved?' moved':'')},
      el('span',{class:'mono'},label),el('span',{class:'mono'},sheet.proposed[key].toFixed(2)),
      el('span',{class:'tag'},moved?'改':'留'));
  }));
  const attempts = sheet.attempts.length ? sheet.attempts.map(item => el('div',{class:'stationrow'},
    el('div',{},el('p',{class:'mono'},item.measurement_code),tag(artifacts,item.artifact)),
    el('div',{},el('p',{class:'mono'},percent(item.probability)),
      el('p',{},item.clean?'判干净，够放映门槛':'未过门槛，留在原单')))
    : [status('还没有现场复测。')];
  return el('details',{open:sheet.status==='open'?'':undefined},
    el('summary',{},el('strong',{class:'mono'},sheet.code),' · ',tag(trials,sheet.status),
      ' · 原检测 ',sheet.base_measurement),
    el('p',{},'改动项 '+sheet.changed_fields.length+' 项（' +
      (sheet.changed_fields.length ? sheet.changed_fields.map(key=>fields[key]).join('、') : '四项都不动') +
      '）· 模型判干净概率 '+percent(sheet.probability)),
    proposed,
    el('h3',{},'现场复测'),
    ...attempts,
    sheet.status==='closed'
      ? el('p',{class:'callout'},'已用 '+sheet.closed_measurement+' 结单，可交给放映交班。')
      : null);
}

export function trialForms(sheet, perform) {
  if (sheet.status !== 'open') return [];
  return [
    el('h3',{},'试调单 '+sheet.code+' · 在办'),
    el('div',{class:'trial-actions'},
      submit('retest-'+sheet.code,[
        input('measurement_code','复测检测单号',{placeholder:'RD-1125-A'}),
        ...Object.entries(fields).map(([key,label]) =>
          input(key,label+' / 实测归一值',{type:'number',min:'0',max:'1',step:'.01',value:String(sheet.proposed[key])}))],
      '按现场实测提交复测',async form=>{
        await perform.retest(sheet.code,form);
      }),
      submit('close-'+sheet.code,[
        select('measurement_code','本期复测',
          sheet.attempts.map(item=>[item.measurement_code,item.measurement_code+' · '+percent(item.probability)])),
      ],'用已存实测结单',async form=>{
        await perform.close(sheet.code,form.get('measurement_code') || null);
      }))];
}
