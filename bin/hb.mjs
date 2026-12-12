#!/usr/bin/env node
import {readFile} from 'node:fs/promises';
const args = process.argv.slice(2);
const help = args.includes('--help') || !args.length;
const schema = {name:'harborbase',version:'0.1.0',environment:['HB_URL','HB_TOKEN'],commands:{'doctor':'GET /api/health','orgs list':'GET /api/orgs','orgs create --name NAME':'POST /api/orgs','projects list':'GET /api/projects','projects create --org ID --name NAME':'POST /api/projects','projects keys --project ID':'GET /api/projects/ID/keys','projects restart --project ID':'POST /api/projects/ID/restart','db tables --project ID':'GET /api/projects/ID/tables','db create-table --project ID --name NAME':'POST /api/projects/ID/tables','db query --project ID --file SQL_FILE':'POST /api/projects/ID/sql','auth get --project ID':'GET /api/projects/ID/auth','auth configure --project ID --file JSON_FILE':'PUT /api/projects/ID/auth','users list --project ID':'GET /api/projects/ID/users','users ban|unban --project ID --user ID':'PUT /api/projects/ID/users/ID','members list --org ID':'GET /api/orgs/ID/members','members create --org ID --name NAME --role viewer|developer|admin [--project ID]':'POST /api/orgs/ID/members','members revoke --org ID --id ID':'DELETE /api/orgs/ID/members/ID','backups list|create --project ID':'GET|POST /api/projects/ID/backups','backups restore --project ID --id BACKUP_ID --confirm PROJECT_ID':'POST /api/projects/ID/backups/ID/restore','functions list --project ID':'GET /api/projects/ID/functions','functions deploy --project ID --name NAME --file TS_FILE':'POST /api/projects/ID/functions','audit':'GET /api/audit','schema':'Print machine-readable command schema'},output:{success:'{ok:true,data:...}',error:'{ok:false,error:{code,message}}',exitCodes:{success:0,input:2,authentication:3,permission:4,network:5,server:1}}};
Object.assign(schema.commands, {
  'db schemas --project ID': 'GET /api/projects/ID/rest',
  'db expose --project ID --schemas public,SCHEMA': 'PUT /api/projects/ID/rest',
  'projects rotate-key --project ID --kind publishable|secret': 'POST /api/projects/ID/keys/rotate/KIND',
  'storage get --project ID': 'GET /api/projects/ID/storage',
  'storage configure --project ID --file JSON_FILE': 'PUT /api/projects/ID/storage',
  'realtime get --project ID': 'GET /api/projects/ID/realtime',
  'realtime enable --project ID': 'PUT /api/projects/ID/realtime',
  'functions deploy --project ID --name NAME --file TS_FILE [--verify-jwt true|false] [--privileged true|false]': 'POST /api/projects/ID/functions',
});
delete schema.commands['functions deploy --project ID --name NAME --file TS_FILE'];
if(help || args[0]==='schema'){console.log(JSON.stringify(schema,null,2));process.exit(0)}
const opts={};const words=[];
for(let i=0;i<args.length;i++){if(args[i].startsWith('--')){const key=args[i].slice(2);if(key==='json'){continue}if(!args[i+1]||args[i+1].startsWith('--')){console.error(JSON.stringify({ok:false,error:{code:'INPUT',message:`Missing value for --${key}`}}));process.exit(2)}opts[key]=args[++i]}else words.push(args[i])}
function requireOpt(key){if(!opts[key])throw Object.assign(new Error(`Required --${key}`),{exit:2});return opts[key]}
function flagValue(key, fallback) {
  if (opts[key] === undefined) return fallback;
  if (opts[key] === 'true') return true;
  if (opts[key] === 'false') return false;
  throw Object.assign(new Error(`Expected true or false for --${key}`), { exit: 2 });
}
async function main(){
 let method='GET',path,body;
 const [group,action]=words;
 const project=()=>`/api/projects/${encodeURIComponent(requireOpt('project'))}`;
 const org=()=>`/api/orgs/${encodeURIComponent(requireOpt('org'))}`;
 if(group==='doctor')path='/api/health';
 else if(group==='audit')path='/api/audit';
 else if(group==='orgs'&&action==='list')path='/api/orgs';
 else if(group==='orgs'&&action==='create'){path='/api/orgs';method='POST';body={name:requireOpt('name')}}
 else if(group==='projects'&&action==='list')path='/api/projects';
 else if(group==='projects'&&action==='create'){path='/api/projects';method='POST';body={org_id:requireOpt('org'),name:requireOpt('name'),site_url:opts['site-url']||'http://localhost:3000'}}
 else if(group==='projects'&&action==='keys')path=project()+'/keys';
 else if(group==='projects'&&action==='rotate-key'){path=project()+'/keys/rotate/'+encodeURIComponent(requireOpt('kind'));method='POST'}
 else if(group==='projects'&&action==='restart'){path=project()+'/restart';method='POST'}
 else if(group==='db'&&action==='tables')path=project()+'/tables';
 else if(group==='db'&&action==='create-table'){path=project()+'/tables';method='POST';body={name:requireOpt('name')}}
 else if(group==='db'&&action==='query'){path=project()+'/sql';method='POST';body={sql:await readFile(requireOpt('file'),'utf8')}}
 else if(group==='db'&&action==='schemas')path=project()+'/rest';
 else if(group==='db'&&action==='expose'){path=project()+'/rest';method='PUT';body={schemas:requireOpt('schemas').split(',').map(s=>s.trim())}}
 else if(group==='storage'&&action==='get')path=project()+'/storage';
 else if(group==='storage'&&action==='configure'){path=project()+'/storage';method='PUT';body=JSON.parse(await readFile(requireOpt('file'),'utf8'))}
 else if(group==='realtime'&&action==='get')path=project()+'/realtime';
 else if(group==='realtime'&&action==='enable'){path=project()+'/realtime';method='PUT'}
 else if(group==='auth'&&action==='get')path=project()+'/auth';
 else if(group==='auth'&&action==='configure'){path=project()+'/auth';method='PUT';body=JSON.parse(await readFile(requireOpt('file'),'utf8'))}
 else if(group==='users'&&action==='list')path=project()+'/users';
 else if(group==='users'&&['ban','unban'].includes(action)){path=project()+'/users/'+encodeURIComponent(requireOpt('user'));method='PUT';body={ban_duration:action==='ban'?'876000h':'none'}}
 else if(group==='members'&&action==='list')path=org()+'/members';
 else if(group==='members'&&action==='create'){path=org()+'/members';method='POST';body={name:requireOpt('name'),role:opts.role||'viewer',project_id:opts.project||null,expires_days:Number(opts.days||30)}}
 else if(group==='members'&&action==='revoke'){path=org()+'/members/'+encodeURIComponent(requireOpt('id'));method='DELETE'}
 else if(group==='backups'&&['list','create'].includes(action)){path=project()+'/backups';method=action==='create'?'POST':'GET'}
 else if(group==='backups'&&action==='restore'){path=project()+'/backups/'+encodeURIComponent(requireOpt('id'))+'/restore';method='POST';body={confirm_project_id:requireOpt('confirm')}}
 else if(group==='functions'&&action==='list')path=project()+'/functions';
 else if(group==='functions'&&action==='deploy'){path=project()+'/functions';method='POST';body={name:requireOpt('name'),code:await readFile(requireOpt('file'),'utf8'),verify_jwt:flagValue('verify-jwt',true),privileged:flagValue('privileged',false)}}
 else throw Object.assign(new Error('Unknown command; use --help'),{exit:2});
 const base=process.env.HB_URL||'http://localhost:5680';
 if(!process.env.HB_TOKEN)throw Object.assign(new Error('Set HB_TOKEN to a scoped access token'),{exit:3});
 const response=await fetch(base.replace(/\/$/,'')+path,{method,headers:{Authorization:`Bearer ${process.env.HB_TOKEN}`,'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined,signal:AbortSignal.timeout(240000)});
 const data=await response.json();
 if(!response.ok)throw Object.assign(new Error(typeof data.detail==='string'?data.detail:JSON.stringify(data.detail)),{exit:response.status===401?3:response.status===403?4:1,status:response.status});
 console.log(JSON.stringify({ok:true,data},null,2));
}
main().catch(error=>{console.error(JSON.stringify({ok:false,error:{code:error.status||error.code||'ERROR',message:error.message}}));process.exit(error.exit||(error instanceof TypeError?5:1))});
