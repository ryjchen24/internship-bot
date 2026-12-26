"""A fake careers site: one Greenhouse/Ashby-style form and a Workday-style
wizard. Records every submission so tests can prove nothing was sent."""

from aiohttp import web

from autofill.tests import mock_accounts

COMBO_JS = """
<style>.opt{display:block}</style><script>
function combo(id, options, async_) {
  const i = document.getElementById(id), c = i.closest('.select__control');
  const list = document.createElement('div'); list.setAttribute('role','listbox'); list.id = id+'-list'; list.hidden = true;
  c.after(list); i.setAttribute('aria-controls', list.id);
  const draw = q => { list.innerHTML=''; list.hidden=false;
    for (const o of options) if ((!async_ && !q) || (q && o.toLowerCase().includes(q.toLowerCase()))) {
      const d=document.createElement('div'); d.setAttribute('role','option'); d.className='opt'; d.textContent=o;
      d.onclick=()=>{ c.querySelectorAll('.select__single-value').forEach(x=>x.remove());
        const v=document.createElement('div'); v.className='select__single-value'; v.textContent=o; c.prepend(v); i.value=''; list.hidden=true;
        i.dispatchEvent(new CustomEvent('picked',{detail:o})); };
      list.append(d); } };
  i.onclick=()=>draw(''); i.oninput=()=>setTimeout(()=>draw(i.value), async_?250:0);
  i.onkeydown=e=>{ if(e.key==='Escape') list.hidden=true; };
}
</script>"""


def combo_html(cid, label):
    return (f'<div class="field-wrapper"><label id="{cid}-label" for="{cid}">{label}</label>'
            f'<div class="select__control"><input id="{cid}" role="combobox" type="text" aria-labelledby="{cid}-label" '
            f'aria-required="{"true" if "*" in label else "false"}"></div></div>')


FORM = """<!doctype html><title>Job Application for SWE Intern</title><body>""" + COMBO_JS + """
<form id=f method=post action=/submit>
<div class=field-wrapper><label for=first_name>First Name*</label><input id=first_name required></div>
<div class=field-wrapper><label for=last_name>Last Name*</label><input id=last_name required></div>
<div class=field-wrapper><label for=email>Email*</label><input id=email required></div>
<div class=field-wrapper><label for=phone>Phone</label><input id=phone type=tel></div>
<div class=field-wrapper><label id=rl>Resume/CV*</label><input type=file id=resume aria-labelledby=rl></div>
<div class=field-wrapper><label id=cl>Cover Letter</label><input type=file id=cover_letter aria-labelledby=cl>
  <button type=button onclick="this.insertAdjacentHTML('afterend','<textarea id=cover_letter_text></textarea>')">Enter manually</button></div>
""" + combo_html("school", "School*") + combo_html("auth", "Are you legally authorized to work in the United States?*") \
    + combo_html("spons", "Will you now or in the future require sponsorship?*") + combo_html("gender", "Gender") \
    + combo_html("status", "If you are a foreign national, will you require sponsorship?") + combo_html("certify", "I certify that everything above is true*") + combo_html("felony", "Have you been convicted of a felony?*") + """
<div class=field-wrapper><label for=ssn>Social Security Number</label><input id=ssn></div>
<div class=field-wrapper><label for=grad>Graduation year*</label><input id=grad type=number required></div>
<div class=field-wrapper><label for=why>Why do you want to work here?*</label><textarea id=why required maxlength=400></textarea></div>
<fieldset><legend>Which offices would you consider?*</legend>
  <label><input type=checkbox name="office[]" value=1>New York</label><label><input type=checkbox name="office[]" value=2>Seattle</label>
  <label><input type=checkbox name="office[]" value=3>London</label></fieldset>
<fieldset><legend>Current year*</legend><label><input type=radio name=yr value=a>Freshman</label><label><input type=radio name=yr value=b>Junior</label></fieldset>
<div class="_fieldEntry_x"><label class="ashby-application-form-question-title _required_">Can you work on-site five days a week?</label>
  <div class="_yesno_1"><button type=button onclick=yn(this)>Yes</button><button type=button onclick=yn(this)>No</button><input type=checkbox name=onsite hidden></div></div>
<label><input type=checkbox id=sms name=sms>I agree to receive text messages about future jobs</label>
<input type=text style="display:none" name=trap>
<button type=submit>Submit application</button></form>
<script>function yn(b){b.parentElement.querySelectorAll('button').forEach(x=>x.classList.toggle('_active_',x===b))}
combo('school',['University of Testing','Testing State University','Other College'],true);
combo('auth',['Yes','No']); combo('spons',['Yes','No']); combo('gender',['Male','Female',"I don't wish to answer"]);
combo('status',['Yes','No - I hold a visa status that never needs sponsorship','N/A - I am a US citizen']); combo('certify',['I certify','I do not certify']); combo('felony',['Yes','No']);
document.getElementById('auth').addEventListener('picked',()=>{ if(document.getElementById('late'))return;
  document.getElementById('f').insertAdjacentHTML('afterbegin','<div class=field-wrapper><label for=late>Preferred name</label><input id=late></div>')});
</script>"""

WORKDAY = """<!doctype html><title>Workday</title><body><div id=app></div><script>
const app=document.getElementById('app'); let step=0;
const bar=n=>`<div data-automation-id=progressBarActiveStep><span>current step ${n} of 4</span><span>${['','My Information','Application Questions','Voluntary Disclosures','Review'][n]}</span></div>`;
const next=t=>`<button type=button data-automation-id=pageFooterNextButton onclick=go()>${t}</button>`;
const lb=(id,l,o)=>`<div data-automation-id="formField-${id}"><label data-automation-id=formLabel>${l}<abbr title=required>*</abbr></label>
  <button type=button id=${id} aria-haspopup=listbox aria-label="${l} Select One Required" onclick="pop('${id}',${JSON.stringify(o).replace(/"/g,"'")})">Select One</button></div>`;
function pop(id,o){document.querySelectorAll('[role=listbox]').forEach(x=>x.remove());const d=document.createElement('ul');d.setAttribute('role','listbox');
  o.forEach(t=>{const li=document.createElement('li');li.setAttribute('role','option');li.textContent=t;li.onclick=()=>{document.getElementById(id).textContent=t;(window.chose||={})[id]=t;d.remove()};d.append(li)});document.body.append(d);
  document.addEventListener('keydown',e=>{if(e.key==='Escape')d.remove()},{once:true})}
const S=[
()=>`<a data-automation-id=autofillWithResume role=button onclick=go() href=#>Autofill with Resume</a><a data-automation-id=applyManually role=button href=#>Apply Manually</a>`,
()=>`<div data-automation-id=formField-email><label>Email</label><input data-automation-id=email type=text></div><input type=password><button data-automation-id=signInSubmitButton type=button onclick=go()>Sign In</button>`,
()=>bar(1)+`<div data-automation-id=formField-fn><label for=fn>First Name<abbr title=required>*</abbr></label><input id=fn></div>`+lb('src','How Did You Hear About Us?',['Job Board','Employee Referral'])+next('Save and Continue'),
()=>bar(2)+lb('auth','Are you legally authorized to work in the United States?',['Yes','No'])
  +lb('talent','By selecting yes, you confirm that you want to join the ASML Global Talent Community and you\u2019ve read and understood the terms and benefits of the ASML Global Talent Community and Privacy Notice for Applicants:',['Yes','No'])
  +lb('edu','What is your highest level of education?',['High School','Associate\u2019s degree','Bachelor\u2019s degree','Master\u2019s degree'])+next('Save and Continue'),
()=>bar(3)+`<div data-automation-id=formField-terms><label><input type=checkbox id=terms required> I have read and agree to the terms and conditions</label></div>`+next('Save and Continue'),
()=>bar(4)+`<p>Check your answers</p><button type=button data-automation-id=pageFooterNextButton onclick="fetch('/submit',{method:'POST'})">Submit</button>`];
function go(){ if(step===2&&!document.getElementById('fn').value){app.insertAdjacentHTML('beforeend','<div data-automation-id=errorBanner>First Name is required</div>');return}
  step++; app.innerHTML=S[step]();} app.innerHTML=S[0]();</script>"""


# Workday's resume steps: hidden file box, slow upload, Next refused until it's done.
WD_RESUME = """<!doctype html><title>Workday</title><body><div id=app></div><script>
const app=document.getElementById('app'); let step=0, up=false, kept=''; window.uploads=[];
const bar=(n,t)=>`<div data-automation-id=progressBarActiveStep><span>current step ${n} of 3</span><span>${t}</span></div>`;
const next=t=>`<button type=button data-automation-id=pageFooterNextButton onclick=go()>${t}</button>`;
const drop=l=>`<div data-automation-id=attachments-FileUpload><div data-automation-id=formField-att><label data-automation-id=formLabel>${l}</label>
  <div id=files></div><div>Drop file here <button type=button data-automation-id=select-files>Select files</button></div>
  <div style="display:none"><input type=file data-automation-id=file-upload-input-ref multiple onchange=took(this)></div></div></div>`;
function took(i){const n=i.files[0].name,size=i.files[0].size;uploads.push(step);i.value='';files.innerHTML='<div role=progressbar>Uploading '+n+'</div>';
  setTimeout(()=>{up=true;kept=n;window.size=size;files.innerHTML=n+'<div data-automation-id=file-upload-successful>Successfully Uploaded!</div>'},1200)}
// Workday's "How Did You Hear": folders that open into more choices.
const SRC=`<div data-automation-id=formField-source><label data-automation-id=formLabel for=src>How Did You Hear About Us?<abbr title=required>*</abbr></label>
  <div data-automation-id=multiSelectContainer><span id=pick></span><input id=src onclick="menu(0)" onkeydown="if(event.key==='Escape')shut()"></div></div>`;
const T=[['Agency','Career Site','Job Board','Social Media'],['Employee Career Site','Acme Careers Website']];
function shut(){document.querySelectorAll('[role=listbox]').forEach(x=>x.remove())}
function menu(n){shut();const d=document.createElement('div');d.setAttribute('role','listbox');T[n].forEach(t=>{const o=document.createElement('div');
  o.setAttribute('data-automation-id','promptOption');o.textContent=t;o.onclick=()=>{ if(!n)return setTimeout(()=>menu(1),300);
  shut();window.source=t;pick.innerHTML='<div data-automation-id=selectedItem>'+t+'</div>'};d.append(o)});document.body.append(d)}
const S=[()=>`<a data-automation-id=autofillWithResume role=button onclick=go() href=#>Autofill with Resume</a>`,
()=>bar(1,'Autofill with Resume')+drop('Upload a file')+next('Continue'),
()=>bar(2,'My Experience')+drop('Upload a file (5MB max)<abbr title=required>*</abbr>')+SRC+next('Save and Continue'),
()=>bar(3,'Review')+`<button type=button data-automation-id=pageFooterNextButton onclick="fetch('/submit',{method:'POST'})">Submit</button>`];
function go(){ if(step&&!up){app.insertAdjacentHTML('beforeend','<div data-automation-id=errorBanner>Upload a file is required</div>');return}
  if(step===1){up=false} step++;
  // The real one attaches the resume it read at the start, a little after the page shows.
  if(step===2&&!location.search.includes('nocarry')) setTimeout(()=>{up=true;files.innerHTML='<div data-automation-id=file-upload-item>'+kept+'<button type=button data-automation-id=delete-file>x</button></div>'},3500); const s=step; app.innerHTML=bar(step,['','Autofill with Resume','My Experience','Review'][step]);
  setTimeout(()=>{app.innerHTML=S[s]()},step>1?900:0);} app.innerHTML=S[0]();</script>"""


# Workable renames its box once it has a file, and empties the input.
REPLACE = """<!doctype html><title>Apply</title><label for=a>First Name*</label><input id=a required><label for=b>Last Name*</label><input id=b required>
<div class=field-wrapper><label for=r>Resume <span id=cap>Choose file</span></label><input type=file id=r name=cv required><span id=has></span></div>
<fieldset><legend>From</legend><div role=group aria-label="current value is MM/YYYY"><input id=m aria-label=Month role=spinbutton><input id=y aria-label=Year role=spinbutton></div></fieldset>
<label for=sc>School</label><input id=sc>
<label for=sm>Start month</label><select id=sm><option value="">Select</option>""" + "".join(f"<option>{i:02}</option>" for i in range(1, 13)) + """</select>
<fieldset><legend>To (Actual or Expected)</legend><div role=group aria-label="current value is MM/YYYY"><input id=em aria-label=Month role=spinbutton><input id=ey aria-label=Year role=spinbutton></div></fieldset>
<button type=submit>Submit</button><script>window.uploads=[];r.onchange=()=>{uploads.push(r.files[0].name);has.textContent=r.files[0].name;cap.textContent='Replace file';r.value=''}</script>"""


def paged(n):
    """A form split over real page loads, ending in a summary."""
    top = f"<!doctype html><title>Apply</title><div class=carousel><button onclick=\"document.title='slide'\">Next</button></div>"
    if n == 1:
        return top + ("<form action=/paged2><label for=a>First Name*</label><input id=a name=a required><label for=b>Last Name*</label><input id=b name=b required>"
                      "<label for=c>Email*</label><input id=c name=c required><label for=r>Resume*</label><input id=r type=file required>"
                      "<button type=submit>Next</button></form>")
    if n == 2:
        return top + ("<div id=x><label for=g>Graduation year*</label><input id=g required><button type=button onclick=\""
                      "if(g.value)setTimeout(()=>{x.innerHTML='<h2>Summary</h2><p>Check your answers</p><button onclick=send()>Continue</button>'},300)\">Save and Continue</button></div>"
                      "<script>function send(){fetch('/submit',{method:'POST'})}</script>")
    return top + ("<label for=a>First Name*</label><input id=a required><p>By clicking Continue you submit your application.</p>"
                  "<button onclick=\"fetch('/submit',{method:'POST'})\">Continue</button>")


def make_app():
    app = web.Application()
    app["submissions"] = []

    async def submit(request):
        app["submissions"].append(await request.text())
        return web.Response(text="Thank you for applying! Your application has been received.")

    def html(body):
        async def handler(_):
            return web.Response(text=body, content_type="text/html")
        return handler

    app.router.add_get("/form", html(FORM))
    app.router.add_get("/form2", html(FORM))
    app.router.add_get("/noai", html(FORM.replace("<form", "<p>Please do not use AI assistants to write your answers.</p><form", 1)))
    app.router.add_get("/landing", html('<title>Job</title><p>Great job</p><a href="/form">Apply Now</a><button onclick="fetch(\'/submit\',{method:\'POST\'})">Easy Apply</button>'))
    app.router.add_get("/closed", html("<title>Job</title><p>This position has been filled.</p>"))
    app.router.add_get("/wd", html(WORKDAY))
    app.router.add_get("/wdresume", html(WD_RESUME))
    app.router.add_get("/replace", html(REPLACE))
    for n in (1, 2, 3):
        app.router.add_get(f"/paged{n}", html(paged(n)))
    app.router.add_post("/submit", submit)
    mock_accounts.add_routes(app)
    return app
