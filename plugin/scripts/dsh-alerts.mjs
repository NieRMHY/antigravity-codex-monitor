// The default recipient is fixed. Explicit destinations require a verified project and inbox.
const output = {schema:{type:'string'}, render:(_,text)=>[{type:'text',text}]};
const parameters = {
  type:'object', additionalProperties:false, required:['message'],
  properties:{
    message:{type:'string', minLength:1, description:'Plain text. First 4000 Unicode characters previewed. Longer reports kept in full.'},
    target:{type:'string',description:'Optional full Antigravity chat ID in the same enabled project. Defaults to the owner. Routing a report does not change management.'},
    dedupe_key:{type:'string', maxLength:96, pattern:'^[a-zA-Z0-9_.:-]{1,96}$'},
    delivery:{type:'string', enum:['record','wake']},
  },
};
const explanations = {
  invalid_object:'Pass one object, e.g. {"message":"Report text"}.',
  invalid_target:'Use the full ID of an eligible chat in this project. Check project access and inbox settings.',
  invalid_message:'message must be a string.',
  empty_message:'message is blank. Submit non-empty text.',
  sensitive_content:'Remove credentials, sensitive links and control characters. Report only the conclusion.',
  invalid_delivery:'delivery must be "wake" (default) or "record".',
  invalid_dedupe_key:'dedupe_key needs 1–96 ASCII letters, digits, underscores, dots, colons or hyphens.',
  permission_revoked:'Notification permission changed. Stop and check the local panel.',
  turn_disabled:'Notifications disabled for this turn. Do not retry.',
  turn_ended:'This turn has ended. Do not retry.',
  unverified_source:'Unverified session or turn. Do not retry.',
  call_limit:'200 accepted calls in this turn. Stop.',
  storage_unavailable:'Storage unavailable before enqueue. Check the Monitor ledger.',
  outcome_unknown:'Enqueue result unknown. Check recent alerts before another call.',
};
const sensitive=/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069\ud800-\udfff]|bearer\s|sk-[A-Za-z0-9_-]{8}|AIza[A-Za-z0-9_-]{10}|-----BEGIN |(?:token|password|api[_-]?key|secret|密钥|密码)\s*[:=：]|https?:\/\/\S+\?/iu;
function validate(data){
  if (!data || typeof data!=='object' || Array.isArray(data)) return ['invalid_object'];
  for (const key of Object.keys(data)) if (!Object.hasOwn(parameters.properties,key)) {
    const field=/^[a-zA-Z_][\w-]{0,31}$/.test(key)&&!sensitive.test(key) ? ' '+key : '';
    return ['unknown_parameter','Remove unknown field'+field+'. Use only message, optional target, dedupe_key and delivery ("wake" or "record").'+
      (key==='severity'?' Describe urgency in message.':'')];
  }
  if (Object.hasOwn(data,'target') && (typeof data.target!=='string' || !/^[a-zA-Z0-9_-]{1,128}$/.test(data.target))) return ['invalid_target'];
  if (typeof data.message!=='string') return ['invalid_message'];
  if (sensitive.test(data.message)) return ['sensitive_content'];
  if (!data.message.trim()) return ['empty_message'];
  if (Object.hasOwn(data,'delivery') && !['wake','record'].includes(data.delivery)) return ['invalid_delivery'];
  if (Object.hasOwn(data,'dedupe_key') && (typeof data.dedupe_key!=='string' || !/^[a-zA-Z0-9_.:-]{1,96}$/.test(data.dedupe_key)))
    return ['invalid_dedupe_key'];
}
export function notifier(agent, {current, authorize, enqueue, diagnose}) {
  const tools=agent.ctx.get('tools');
  const definition={
    name:'notify_commander',host:'independent',parameters,output,
    description:'Notify the original chat or explicitly target a permitted project chat by ID. Pass an object with message (required text), optional target (full destination chat ID), optional dedupe_key (1–96 ASCII letters, digits, _ . : -) and delivery (wake by default, record for a local note). Any extra field rejects the call. Preview 4000 Unicode characters, full text retained. No secrets. Fix input errors before retrying. A queued result means pending delivery.',
    async execute(data,exec){
      const run=current();
      const reject=(code,hint)=>{
        if(run && exec.agent===agent)try{diagnose(run,code)}catch{}
        return 'rejected ['+code+'] '+(hint||explanations[code]);
      };
      if(exec.agent!==agent || typeof exec.callId!=='string'||!exec.callId)return reject('unverified_source');
      if(!run||!run.valid||exec.signal?.aborted)return reject('turn_ended');
      let blocked;
      try {blocked=authorize(run)} catch{return reject('storage_unavailable')}
      if(blocked)return reject(blocked);
      const error=validate(data);
      if(error)return reject(...error);
      const accepted=run.acceptedNotices??=new Map();
      if(accepted.has(exec.callId))return accepted.get(exec.callId);
      if(accepted.size>=200)return reject('call_limit');
      const message=data.message.replace(/\r\n?/g,'\n').trim();
      let result;
      try {result=enqueue(run,{...data,message},exec.callId)} catch{return reject('outcome_unknown')}
      if(!['queued','recorded','merged'].includes(result))return reject(result||'outcome_unknown');
      accepted.set(exec.callId,result);
      return result;
    },
  };
  const release=tools.register(definition);
  try{
    if(tools.get(definition.name,agent)!==definition && !(tools.get('run_code',agent)&&
        tools.selectBaseRoot?.(agent)?.bindings?.(agent)?.includes(definition)))
      throw Error('DSH preset does not expose the scoped alert tool');
    return release;
  }catch(e){release();throw e}
}
export function scheduleCapable(ctx) {
  let service;
  try {service=ctx.get('schedule')} catch{return false}
  return ['create','view','edit','list'].every(name=>typeof service?.[name]==='function');
}
