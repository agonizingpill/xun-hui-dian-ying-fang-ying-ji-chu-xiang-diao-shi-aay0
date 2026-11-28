import {el} from '../dom.js';
import {studio} from '../booth-api.js';
import {artifacts,booths,desk,fields} from '../booth-state.js';
import {input,mayWrite,percent,select,submit} from '../inputs.js';
import {status,titleBlock} from '../widgets.js';
import {pattern,votes,measurement} from '../components/card-readout.js';
import {trialForms,trialSheet} from '../components/trial-sheet.js';
import {showPicker} from '../components/show-picker.js';
import {tag} from '../components/status-tag.js';

export async function optics(root,role) {
  const picker=el('div',{});
  const reading=el('section',{class:'action'});
  const bench=el('section',{class:'ledger bench'});
  const result=el('section',{class:'ledger'});
  const {booths:all}=await studio.board();
  async function load(code) {
    const data=await studio.reports(code);
    const booth=data.booth;
    if (desk.booth!==code) return;
    const openSheet=data.trials.find(item=>item.status==='open');
    result.replaceChildren(el('div',{class:'light-table'},pattern(booth.title_card),
      el('div',{class:'exposure'},el('strong',{},booth.title_card),tag(booths,booth.state),
        el('span',{class:'mono'},'电气 '+booth.receipt_revision+' · 光学 '+booth.optical_epoch))),
      el('h2',{},'历次校准'),data.reports.length ? el('div',{class:'film'},data.reports.map(measurement))
        : status('本放映位还没有签入的校准。'));
    reading.replaceChildren(el('h2',{},'实测校准卡'));
    bench.replaceChildren(el('h2',{},'试调单'),
      status('拿已签入的检测开单：按现场可调刻度找改动项最少、又能判干净并达到放映门槛的组合。'),drawTrial(data,openSheet));
    if (!mayWrite(role) || ['survey','cleared'].includes(booth.state)) {
      reading.append(status('等待有效电气回执，已放行的场次进入归箱。'));
      return;
    }
    const source=data.active_loan?.original_measurement;
    reading.append(submit('checkout',[input('card','校准卡码',{value:booth.title_card}),
      ...(source?[input('source_measurement','引用原异常段',{value:source})]:[]),
      el('div',{class:'fields'},Object.entries(fields).map(([key,label]) =>
        input(key,label+' / 归一值',{type:'number',min:'0',max:'1',step:'.01',value:'.12'})))],
    '判别画质',async form=>{
      const sensors=Object.fromEntries(Object.keys(fields).map(key=>[key,Number(form.get(key))]));
      const command=await studio.test(code,{card:form.get('card'),source_measurement:form.get('source_measurement'),...sensors});
      const prediction=await studio.result(command.token,job=>{
        if (job.status==='queued') result.prepend(status('计算待命'));
      });
      if(prediction.status!=='ready') throw new Error(prediction.detail);
      if(desk.booth!==code || !result.isConnected) return;
      const rating=prediction.result;
      result.replaceChildren(el('h2',{},'校准判别回执'),el('div',{class:'callout'},
        tag(artifacts,rating.artifact),el('span',{class:'mono'},' · '+percent(rating.probability))),
        votes(rating),el('p',{class:'mono'},rating.model_version+' · 模拟留出 '+rating.holdout.holdout+' 条'),
        submit('save-card',[input('code','检测单号',{placeholder:'RD-1124-A'})],'签入检测单',async values=>{
          const record=await studio.save({code:values.get('code'),token:command.token});
          desk.fault=record.artifact==='soft_focus'?record.code:null;
          await load(code);
          result.prepend(status(record.code+' 检测单已签入。','ok'));
        }));
    }));
  }
  function drawTrial(data,openSheet) {
    const box=el('div',{class:'film'},data.trials.length?data.trials.map(trialSheet)
      : status('本放映位还没有试调单。'));
    if (!mayWrite(role)) return box;
    if (openSheet) {
      box.append(...trialForms(openSheet,{
        retest: async (sheet,form)=>{
          const reading_={card:data.booth.title_card,source_measurement:openSheet.base_measurement};
          for (const key of Object.keys(fields)) reading_[key]=Number(form.get(key));
          const command=await studio.trialRetest(desk.booth,sheet,reading_);
          const job=await studio.result(command.token,st=>{if(st.status==='queued') box.prepend(status('复测计算待命'));});
          if (job.status!=='ready') throw new Error(job.detail);
          const saved=await studio.save({code:form.get('measurement_code'),token:command.token});
          const passed=saved.artifact==='clean'&&saved.probability>=.8;
          await load(desk.booth);
          bench.append(status(saved.code+' 复测已签入 · '+artifacts[saved.artifact]+' '+percent(saved.probability)+
            '（'+(passed?'判干净，可结单':'未过门槛，留在原单')+'）',passed?'ok':'error'));
        },
        close: async (sheet,measurement_code)=>{
          const closed=await studio.trialClose(desk.booth,sheet,{measurement_code});
          await load(desk.booth);
          bench.append(status('试调单 '+closed.code+' 已用 '+closed.closed_measurement+' 结单。','ok'));
        }}));
      return box;
    }
    const latest=data.reports.find(item=>item.receipt_revision===data.booth.receipt_revision &&
      item.optical_epoch===data.booth.optical_epoch);
    if (!latest) {
      box.append(status('先在当前电气与光学版本下签入一条检测，再从它开试调单。'));
      return box;
    }
    const dialInputs=Object.entries(fields).map(([key,label]) =>
      input('dial-'+key,label+' 可调档位（逗号分隔，留空用整段 0.01）',{placeholder:'例如 0.00,0.05,0.10'}));
    box.append(submit('trial-open',[select('measurement_code','原检测',
      [[latest.code,latest.code+' · '+artifacts[latest.artifact]+' '+percent(latest.probability)]]),
      ...dialInputs],
    '开试调单',async form=>{
      const dials={};
      for (const key of Object.keys(fields)) {
        const raw=(form.get('dial-'+key)||'').split(',').map(text=>text.trim()).filter(Boolean);
        if (raw.length) dials[key]=raw.map(Number);
      }
      const opened=await studio.trialOpen(desk.booth,{
        measurement_code:form.get('measurement_code'),
        ...(Object.keys(dials).length?{dials}:{})});
      await load(desk.booth);
      bench.append(status(opened.reused?'已有在办单，接着办 '+opened.sheet.code
        :opened.sheet.code+' 已开单：改动 '+opened.sheet.changed_fields.length+' 项。','ok'));
    }));
    return box;
  }
  picker.append(showPicker(all,code=>load(code).catch(error=>result.replaceChildren(status(error.message,'error')))));
  root.replaceChildren(titleBlock('巡回放映 / 光学', '校准卡画质判别','输入卡面测得的四项特征。更换镜头后要引用同一异常片段重新检测。'),
    picker,el('div',{class:'spread reversed'},reading,result),bench);
  await load(desk.booth);
}
