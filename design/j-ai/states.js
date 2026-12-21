'use strict';
// Fictional data only. Render the shipping views without loading app.js, any SDK or an API client.
(() => {
  const j=window.HopeJJourney,mobile=window.HopeMobile;
  const index=Number(document.body.dataset.sample);
  const initial='毕业前想上台唱自己写的歌，又怕一紧张就忘词。';
  const question='第一次上台，怎样就算成功？';
  const answer='能开口唱出第一句，就够了。';
  const correction='我其实是想唱给妈妈听。她还不知道我会写歌。';
  const trial='毕业前，我想站上舞台，唱出自己写下的第一句歌词。';
  const wish='毕业前，我想站在台上，把自己写的歌唱给妈妈听。';
  const date='2027-12-31',deadline='2027-01-01T21:30:00+08:00';
  const phrases=[initial,answer,correction],targets=[{target_name:'第3席 · 阿宁'}];
  const state={date,deadline,options:[],input:'',phrases:[initial],wish,hasDraft:true,isTrial:true};
  const handlers=names=>Object.fromEntries(('back '+names).split(' ').map(k=>[k,()=>{}]));
  const ready=(props={})=>j.ready({...state,phrases,...props},handlers('save tone audience phrase seal feedback history restart'));
  const opening={...state,starter:'明年这个时候，你最希望有什么不一样，或者有什么能一直不变？',input:initial};
  const original={unlock_date:date,sealed_at:'2026-12-31T21:42:00+08:00'};
  const showSheet=(title,fields,submit,note)=>{
    mobile.form(title,fields,submit,note);
    document.getElementById('input-sheet').classList.add('j-guide-sheet');
  };
  const pick=(title,label,labels,submit,note,choice)=>{
    showSheet(title,[{label,required:true,choices:labels.map((label,i)=>({label,value:String(i)}))}],submit,note);
    document.querySelectorAll('#sheet-fields input')[choice].checked=true;
  };
  switch(index){
    case 0:
      j.opening(opening,handlers('hand inspire ask finish keep'));break;
    case 1:
      j.questioning({...state,previous:initial,question,options:['唱完整首歌','把歌词唱给朋友听']},
        handlers('hand other ask finish restart phrase'));break;
    case 2:
      j.questioning({...state,previous:initial,question,input:answer},handlers('hand ask finish restart phrase'));break;
    case 3:
      ready({wish:trial,phrases:[initial,answer],analysis:'你说，能唱出第一句，就够了。'});break;
    case 4:
      j.feedback({...state,wish:trial,input:correction,phrases:[initial,answer]},handlers('ask finish hand restart phrase'));break;
    case 5:
      ready();
      document.querySelector('.j-phrases').open=true;break;
    case 6:
      ready();
      pick('换一次语气','你想怎么说？',['温柔','坚定'],'请 AI 润色',
        '只把已保存的这句话交给 Kimi 润色。每席只能成功换一次语气。',0);break;
    case 7:
      ready();
      pick('提前分享这一句','先让谁读到？',['给 第2席 · 阿宁 看这一句','给 第3席 · 阿宁 看这一句'],
        '核对分享对象','只分享正文，问答与简析保密。下一步再确认发送。',1);break;
    case 8:
      ready({targets});
      showSheet('确认并封存',[],'确认并封存','确认封存：'+wish+'\n开封日：'+date+'\n可看这一句：'+targets[0].target_name+'\n封存后不可修改。');break;
    case 9:
      ready({targets});
      showSheet('换件事，重新想',[],'清空并重新开始',
        '将清空这一席未封存的对话和草稿，原分享和回应会失效，无法恢复。填写截止时间和已用 AI 额度不变。');break;
    case 10:
      j.paused({...state,input:correction,phrases:[initial,answer],
        status:'AI 暂时无法整理这次回答，你已写下的内容仍在，可以继续手写或稍后再试。'},
        handlers('hand retry keep phrase restart'));break;
    case 11:
      j.paused({...state,phrases,status:'这份愿望的 AI 用量已用完。可以挑一句原话，也可以自己写完。'},
        handlers('hand keep phrase restart'));break;
    case 12:
      j.revisit({...original,revisit_question:question},handlers('answer skip'));break;
    case 13:
      j.reveal({...original,final_wish:wish,original_input:initial,revisit_question:question,
        revisit_old_answer:answer,revisit_new_answer:'我唱到一半忘了词。看见妈妈在笑，我又接着唱了。'}, {},handlers('history outcome restart'));break;
    case 14:
      j.reveal({...original,final_wish:'春天，带妈妈坐慢车去看一次海。'}, {},handlers('outcome restart'));break;
  }
  // The paper grows with the actual text. Never scale a long state into a single viewport.
  const root=document.querySelector('.shell');
  new ResizeObserver(()=>{
    if(window.frameElement)window.frameElement.style.height=Math.ceil(root.getBoundingClientRect().height)+'px';
  }).observe(root);
})();
