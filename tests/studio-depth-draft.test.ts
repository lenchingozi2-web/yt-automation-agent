import { test } from "node:test";
import assert from "node:assert/strict";
import { prepareBriefingPacket, briefingDraftResearch, researchedDraft, briefingPubmedRecords, pubmedXmlRecords } from "../src/lib/studio-research.ts";

test("Daily research is prepared once and reused by every duration without literature requests", async()=>{
  const original=globalThis.fetch, oldKey=process.env.GEMINI_API_KEY;
  process.env.GEMINI_API_KEY="fixture-only";
  let lookups=0, plans=0, searches=0, chapters=0, audits=0, failAudits=false, repairProbe=false, repairs=0, persistentInteriorClaim=false;
  const writtenChapters=new Set<string>();
  const record=(n:number)=>({pmid:String(n),title:`Verified learning evidence ${n}`,journalTitle:`Journal ${n}`,
    pubYear:"2026",abstractText:`This source ${n} reports learning methods, the observed finding, a distinct comparison and its limitations. `.repeat(15)});
  globalThis.fetch=async(input,init)=>{
    const url=String(input);
    if(url.includes("europepmc")){
      lookups++;
      const exact=new URL(url).searchParams.get("query")?.includes("EXT_ID:");
      if(!exact){
        searches++;
        assert.ok((new URL(url).searchParams.get("query")?.match(/TITLE_ABS:/g)??[]).length<=3,"Over-specific deep search can miss relevant context");
      }
      return Response.json({resultList:{result:exact?[record(1),record(2)]:Array.from({length:5},(_,i)=>record(3+(searches-1)*5+i))}});
    }
    if(url.includes("api.ies.ed.gov")) { lookups++; return Response.json({response:{docs:[]}}); }
    assert.ok(url.includes("generativelanguage.googleapis.com"),"Unexpected external request");
    const body=JSON.parse(String(init?.body));
    const prompt:string=body.contents[0].parts[0].text;
    let response:unknown;
    if(prompt.includes("Plan deeper research for ONE")) { plans++; response={queries:["retrieval practice classroom learning memory outcomes", "feedback comparison", "independent replication", "retention mechanism", "classroom application", "study limitations"]}; }
    else if(prompt.includes("Act as an independent long-video research editor"))response={sufficient:true,chapters:Array.from({length:8},(_,i)=>({
      title:`Research chapter ${i+1}`,question:`What does distinct question ${i+1} establish?`,
      key_points:Array.from({length:4},(_,n)=>({point:`Research point ${i+1}.${n+1} requires a distinct explanation grounded in its assigned source.`,source_id:n%2?(i+1)%8+1:i+1})),source_ids:[i+1,(i+1)%8+1]}))};
    else if(prompt.includes("Fact-check this long-video outline"))response={issues:[]};
    else if(prompt.includes("You are an independent fact checker")){
      audits++;
      const payload=JSON.parse(prompt.split("\n").find(line=>line.startsWith("{")&&line.includes('"scenes"'))!);
      const needsRepair=repairProbe && payload.scenes.some((scene:{scene_number:number;narration:string})=>scene.scene_number===1&&!scene.narration.includes("Imagine"));
      const disputed=payload.scenes.find((scene:{narration:string})=>scene.narration.includes("Unsupported fixture claim"));
      response={issues:failAudits?["Scene 1 claims an unsupported benefit"]:needsRepair?["Scene 1 claims an unsupported benefit; see scene 2 for context"]:disputed?[`Scene ${disputed.scene_number}: Unsupported fixture claim.`]:[]};
    }
    else if(prompt.includes("Fix every audit finding")){
      if(repairProbe&&!failAudits){
        repairs++;
        const payload=JSON.parse(prompt.split("\n").find(line=>line.startsWith("{")&&line.includes('"issues"'))!);
        assert.deepEqual(payload.scenes.map((scene:{scene_number:number})=>scene.scene_number),[1]);
        response={title:"Unrequested title change", scenes:[
          {scene_number:1,narration:"Journal 1 is the source of this discussion. Imagine a learner comparing two fictional study approaches, writing down both options, and asking which question would help them understand that contrast.",search_queries:["student notebook"],source_ids:[1]},
          {scene_number:2,narration:"UNREQUESTED CHANGE",source_ids:[],search_queries:["wrong"]}]};
      }else response={scenes:[]};
    }
    else if(prompt.includes("You are a YouTube editorial packaging specialist"))response={candidates:[]};
    else{
      const packetLine=prompt.split("\n").find(line=>line.startsWith("{")&&line.includes('"chapter_plan"'));
      assert.ok(packetLine,"Chapter writer did not receive its research packet");
      const packet=JSON.parse(packetLine!);
      writtenChapters.add(packet.chapter_plan.title);
      assert.ok(packet.evidence.length<=5,"Chapter prompts must not resend the entire packet");
      const id=packet.chapter_plan.source_ids[0];
      chapters++;
      const requested=/Plan around (\d+) scenes and (\d+) total spoken words/.exec(prompt)!;
      const sceneCount=Number(requested[1]), wordsPerScene=Math.round(Number(requested[2])/sceneCount*((chapters===5||chapters===6)?.6:1));
      const narration=(n:number)=>`Journal 1 explains this illustrative learning example ${n}. The learner compares two study approaches, checks the reasoning carefully, then considers a distinct limitation before drawing a cautious conclusion from the available evidence.`.split(" ").slice(0,wordsPerScene).join(" ")+".";
      response={title:"How feedback changes what students learn",description:"A careful explanation of learning evidence.",tags:["learning"],thumbnail_title:"The Feedback Gap",
        chapter_title:packet.chapter_plan.title,scenes:Array.from({length:sceneCount},(_,i)=>({narration:(persistentInteriorClaim&&packet.chapter_plan.title==="Research chapter 1"&&i===2?"Unsupported fixture claim. ":"")+narration((chapters-1)*sceneCount+i+1),search_queries:["student learning"],source_ids:[1,id]}))};
    }
    return Response.json({candidates:[{content:{parts:[{text:JSON.stringify(response)}]}}]});
  };
  try{
    const story = {title:"Feedback and learning",hook_summary:"A source-checked learning finding.",references:["https://pubmed.ncbi.nlm.nih.gov/1/","https://pubmed.ncbi.nlm.nih.gov/2/"]};
    await assert.rejects(researchedDraft("Explain this story",1800,"16:9",[],story), /daily research is not complete/);
    assert.equal(lookups,0);
    const research_packet = await prepareBriefingPacket(story);
    const prepared = { ...story, research_packet };
    const initialLookups = lookups;
    assert.equal(plans,1);
    for (const seconds of [60,180,300,600,720,900,1200,1800]) {
      const input = briefingDraftResearch(prepared,seconds);
      assert.ok(input.evidence.length >= 2);
      if(seconds >= 900) assert.equal(input.chapters.length, seconds===1800?8:seconds===1200?6:4);
    }
    const draft=await researchedDraft("Explain this story",1800,"16:9",[],prepared);
    assert.equal(draft.duration_seconds,1800);
    assert.equal(draft.format,"16:9");
    assert.equal(writtenChapters.size,8);
    assert.ok(chapters<=16);
    assert.ok(searches>=3&&searches<=6);
    assert.ok(audits>=8);
    assert.equal(lookups,initialLookups);
    assert.equal(plans,1);
    assert.ok(draft.sources!.length>=8);
    assert.equal(draft.scenes.filter(s=>s.chapter_title).length,8);
    assert.ok(draft.scenes.length<=160);
    assert.ok(draft.scenes.reduce((sum,s)=>sum+s.narration.split(/\s+/).length,0)>=3645);
    assert.ok(draft.description.includes("https://pubmed.ncbi.nlm.nih.gov/1/"));
    repairProbe=true;
    const repaired=await researchedDraft("Explain this story",1800,"16:9",[],prepared);
    assert.equal(repairs,1);
    assert.ok(repaired.scenes[0].narration.includes("Imagine"));
    assert.ok(!repaired.scenes.some(s=>s.narration.includes("UNREQUESTED CHANGE")));
    assert.notEqual(repaired.title,"Unrequested title change");
    repairProbe=false;
    persistentInteriorClaim=true;
    const salvaged=await researchedDraft("Explain this story",1800,"16:9",[],prepared);
    assert.ok(!salvaged.scenes.some(scene=>scene.narration.includes("Unsupported fixture claim")));
    assert.equal(salvaged.scenes.filter(scene=>scene.chapter_title).length,8);
    assert.ok(salvaged.scenes.reduce((sum,s)=>sum+s.narration.split(/\s+/).length,0)>=3645);
    persistentInteriorClaim=false;
    failAudits=true;
    await assert.rejects(researchedDraft("Explain this story",1800,"16:9",[],prepared),/claims its sources did not support/);
    assert.equal(lookups,initialLookups);
    assert.equal(plans,1);
  }finally{
    globalThis.fetch=original;
    if(oldKey===undefined)delete process.env.GEMINI_API_KEY;else process.env.GEMINI_API_KEY=oldKey;
  }
});

test("exact PubMed lookup recovers from Europe PMC timeout without substituting sources", async () => {
  const original=globalThis.fetch;
  const abstract="A controlled research study reported the original outcome and comparator. ".repeat(5);
  const article=(id:string,publication="Journal Article")=>`<PubmedArticle><MedlineCitation><PMID Version="1">${id}</PMID><Article><Journal><JournalIssue><PubDate><Year>2026</Year></PubDate></JournalIssue><Title>Independent Journal</Title></Journal><ArticleTitle>A verified <i>research</i> report</ArticleTitle><Abstract><AbstractText Label="RESULTS">${abstract}</AbstractText></Abstract><PublicationTypeList><PublicationType>${publication}</PublicationType></PublicationTypeList></Article></MedlineCitation></PubmedArticle>`;
  let primary=0, fallback=0;
  globalThis.fetch=async input=>{
    const url=String(input);
    if(url.includes("europepmc")) {primary++;throw new DOMException("request timed out", "TimeoutError");}
    fallback++;
    assert.equal(new URL(url).searchParams.get("id"),"1,2");
    return new Response("<PubmedArticleSet>"+article("2")+article("1")+article("3")+"</PubmedArticleSet>");
  };
  try{
    const found=await briefingPubmedRecords(["1","2"]);
    assert.deepEqual(found.map(r=>r.pmid).sort(),["1","2"]);
    assert.equal(primary,2);
    assert.equal(fallback,1);
    assert.deepEqual(pubmedXmlRecords(article("1","Retracted Publication"),["1"]),[]);
    assert.deepEqual(pubmedXmlRecords(article("3"),["1"]),[]);
  }finally{globalThis.fetch=original;}
});
