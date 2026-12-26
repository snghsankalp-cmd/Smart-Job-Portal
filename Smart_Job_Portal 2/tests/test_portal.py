import io
import re
import secrets
import tempfile
import unittest
from pathlib import Path

from sqlalchemy import select
from werkzeug.security import check_password_hash, generate_password_hash
from app import create_app, User, Job, Application, RecoveryLookup
from demo_jobs import DEMO_JOBS

class PortalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(dict(TESTING=True, SECRET_KEY='test-secret',
            DB_URL='sqlite:///'+str(Path(self.tmp.name)/'test.db'),
            ADMIN_USERNAME='portal-admin', ADMIN_PASSWORD='test-secret-admin-2026',
            SEED_DEMO_JOBS=False))
        self.candidate = self.app.test_client()
        self.admin = self.app.test_client()
        self.recruiter = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def post(self, c, path, data=None, page=None, **kwargs):
        if page: c.get(page)
        with c.session_transaction() as session:
            token = session.get('_csrf')
        self.assertTrue(token, path)
        return c.post(path, data=dict(data or {}, _csrf=token), **kwargs)

    def register(self, client, email, role='candidate'):
        path='/register' if role=='candidate' else '/recruiter-register'
        data=dict(name='Test Candidate' if role=='candidate' else 'Test Recruiter',email=email,
                  password='good-pass-2026',confirm='good-pass-2026')
        if role=='recruiter': data['company']='Sample Company'
        response=self.post(client,path,data,page=path)
        self.assertEqual(response.status_code,200)
        code=re.search(rb'class="recovery">([\w-]+)</div>',response.data)
        self.assertIsNotNone(code)
        return code.group(1).decode()

    def login(self, client, email, role='candidate', password='good-pass-2026'):
        path='/login' if role=='candidate' else '/recruiter-login'
        return self.post(client,path,dict(email=email,password=password),page=path)

    def admin_login(self):
        r=self.post(self.admin,'/admin-login',dict(username='portal-admin',password='test-secret-admin-2026'),page='/admin-login')
        self.assertEqual(r.status_code,302)
        self.assertTrue(r.location.endswith('/admin-dashboard'))
        self.assertEqual(self.admin.get('/admin-dashboard').status_code,200)

    def post_job(self, c, company='Company'):
        data=dict(title='Software Support',company=company,location='Bengaluru',salary='₹3 LPA',
                  job_type='Full-time',description='Provide customer and IT support.',skills='Communication, SQL')
        r=self.post(c,'/add-job',data,page='/add-job')
        self.assertEqual(r.status_code,302)
        with self.app.extensions['cv_db']() as db:
            return db.scalar(select(Job.id).order_by(Job.id.desc()))

    def test_complete_candidate_admin_workflow(self):
        code=self.register(self.candidate,'candidate@example.com')
        self.assertEqual(self.login(self.candidate,'candidate@example.com').status_code,302)
        self.assertEqual(self.candidate.get('/dashboard').status_code,200)
        for path in ['/admin-dashboard','/admin/users','/manage-jobs','/applicants','/add-job','/recruiter-dashboard']:
            self.assertEqual(self.candidate.get(path).status_code,403,path)
        self.assertEqual(self.candidate.post('/logout').status_code,400)
        self.admin_login()
        self.assertEqual(self.admin.get('/dashboard').status_code,403)
        job=self.post_job(self.admin)
        self.assertIn(b'Software Support',self.candidate.get('/jobs?search=Software').data)
        self.assertNotIn(b'Software Support',self.candidate.get('/jobs?search=unmatched').data)
        self.assertEqual(self.candidate.get(f'/jobs/{job}').status_code,200)
        data=b'Professional summary: entry-level developer. Education BCA. Projects built a Flask app. Skills Python SQL. email test@example.com'
        response=self.post(self.candidate,'/resume-ai',dict(resume_file=(io.BytesIO(data),'resume.txt'),save_resume='yes'),page='/resume-ai',content_type='multipart/form-data')
        self.assertEqual(response.status_code,200)
        self.assertIn(b'CHECKLIST SCORE',response.data)
        self.assertEqual(self.candidate.get('/profile/resume').data,data)
        self.assertEqual(self.post(self.candidate,f'/apply/{job}',dict(note='I am interested.'),page=f'/jobs/{job}').status_code,302)
        self.assertIn(b'Software Support',self.candidate.get('/applied-jobs').data)
        self.post(self.candidate,f'/apply/{job}',page=f'/jobs/{job}')
        with self.app.extensions['cv_db']() as db:
            apps=db.scalars(select(Application)).all()
            self.assertEqual(len(apps),1)
            item=apps[0].id
            u=db.scalar(select(User).where(User.email=='candidate@example.com'))
            self.assertNotEqual(u.password,'good-pass-2026')
            self.assertTrue(check_password_hash(u.password,'good-pass-2026'))
        self.assertEqual(self.admin.get('/applicants').status_code,200)
        self.assertEqual(self.admin.get(f'/applicants/{item}/resume').data,data)
        self.assertEqual(self.candidate.get(f'/applicants/{item}/resume').status_code,403)
        self.assertEqual(self.post(self.admin,f'/applicants/{item}/status',dict(status='Shortlisted'),page='/applicants').status_code,302)
        self.assertIn(b'Shortlisted',self.candidate.get('/applied-jobs').data)
        # reset rotates recovery secret and invalidates existing sessions
        reset_client=self.app.test_client()
        result=self.post(reset_client,'/forgot-password',dict(email='candidate@example.com',recovery=code,password='new-pass-2026',confirm='new-pass-2026'),page='/forgot-password')
        self.assertIn(b'Recovery code updated',result.data)
        self.assertEqual(self.candidate.get('/dashboard').status_code,302)
        self.assertNotEqual(self.login(self.candidate,'candidate@example.com').status_code,302)
        self.assertEqual(self.login(self.candidate,'candidate@example.com',password='new-pass-2026').status_code,302)
        self.assertEqual(self.post(self.admin,f'/manage-jobs/{job}/toggle',page='/manage-jobs').status_code,302)
        self.assertNotIn(b'Software Support',self.candidate.get('/jobs').data)

    def test_recruiter_separation_and_profile_isolation(self):
        self.register(self.candidate,'candidate@example.com')
        self.register(self.recruiter,'recruiter@example.com','recruiter')
        self.assertEqual(self.login(self.recruiter,'recruiter@example.com').status_code,200)
        self.assertEqual(self.login(self.recruiter,'recruiter@example.com','recruiter').status_code,302)
        self.assertEqual(self.recruiter.get('/recruiter-dashboard').status_code,200)
        self.assertEqual(self.recruiter.get('/admin/users').status_code,403)
        self.assertEqual(self.recruiter.get('/resume-ai').status_code,403)
        self.admin_login()
        adminjob=self.post_job(self.admin,'Admin Company')
        recruiterjob=self.post_job(self.recruiter,'Recruiter Company')
        self.assertNotIn(b'Admin Company',self.recruiter.get('/manage-jobs').data)
        self.assertEqual(self.recruiter.get(f'/manage-jobs/{adminjob}/edit').status_code,403)
        self.assertEqual(self.recruiter.get(f'/manage-jobs/{recruiterjob}/edit').status_code,200)
        self.login(self.candidate,'candidate@example.com')
        self.assertEqual(self.post(self.candidate,'/profile',dict(name='Private Candidate',phone='12345678',skills='Private Skills',bio='Private Bio'),page='/profile').status_code,302)
        self.assertIn(b'Private Skills',self.candidate.get('/profile').data)
        self.assertNotIn(b'Private Skills',self.recruiter.get('/profile').data)
        self.post(self.candidate,f'/apply/{adminjob}',page=f'/jobs/{adminjob}')
        self.assertNotIn(b'candidate@example.com',self.recruiter.get('/applicants').data)
        self.post(self.candidate,f'/apply/{recruiterjob}',page=f'/jobs/{recruiterjob}')
        self.assertIn(b'candidate@example.com',self.recruiter.get('/applicants').data)
        self.assertEqual(self.recruiter.get('/applicants/1/resume').status_code,403)

    def test_twenty_seed_jobs_and_upgrade(self):
        url='sqlite:///'+str(Path(self.tmp.name)/'demo.db')
        config=dict(TESTING=True,SECRET_KEY='seed-test',DB_URL=url,SEED_DEMO_JOBS=False)
        old=create_app(config)
        with old.extensions['cv_db']() as db:
            # Simulate the previous release with four examples and an existing custom job.
            for i,(title,company,location,salary,kind,description,skills) in enumerate(DEMO_JOBS[:4]):
                db.add(Job(title=title,company=company,location=location,salary=salary,job_type=kind,
                    description=description,skills=skills,demo=True,active=(i!=0)))
            db.add(Job(title='Custom vacancy',company='Custom employer',location='Pune',salary='Negotiable',
                job_type='Full-time',description='Existing listing.',skills=''))
            db.commit()
        config['SEED_DEMO_JOBS']=True
        for _ in range(2):
            upgraded=create_app(config)
            with upgraded.extensions['cv_db']() as db:
                jobs=db.scalars(select(Job)).all()
                self.assertEqual(len(jobs),21)
                self.assertEqual(sum(j.demo for j in jobs),20)
                self.assertFalse(next(j for j in jobs if j.title==DEMO_JOBS[0][0]).active)
        fresh=create_app(dict(config, DB_URL='sqlite:///'+str(Path(self.tmp.name)/'fresh.db')))
        with fresh.extensions['cv_db']() as db:
            jobs=db.scalars(select(Job)).all()
            self.assertEqual(len(jobs),20)
            self.assertTrue(all(j.demo and j.active for j in jobs))
            job_ids=[j.id for j in jobs]
        c=fresh.test_client()
        board=c.get('/jobs')
        self.assertIn(b'20 listing(s) found',board.data)
        self.assertIn(b'Airport Customer Service Executive',board.data)
        self.register(c,'demo-applicant@example.com')
        self.assertEqual(self.login(c,'demo-applicant@example.com').status_code,302)
        for job_id in job_ids:
            page=c.get(f'/jobs/{job_id}')
            self.assertIn(b'Demo listing', page.data)
            self.assertEqual(self.post(c,f'/apply/{job_id}',dict(note='Demo application'),page=f'/jobs/{job_id}').status_code,302)
        with fresh.extensions['cv_db']() as db:
            self.assertEqual(len(db.scalars(select(Application)).all()),20)

    def test_recovery_login_id_and_password(self):
        email='recover@example.com'
        code=self.register(self.candidate,email)
        recruiter_code=self.register(self.recruiter,'recruiter-recover@example.com','recruiter')
        visitor=self.app.test_client()
        self.assertIn(b'Forgot login ID?',visitor.get('/login').data)
        self.assertIn(b'Forgot admin ID or password?',visitor.get('/admin-login').data)
        self.assertNotIn(b'portal-admin',visitor.get('/admin-recovery').data)
        self.assertNotIn(b'test-secret-admin-2026',visitor.get('/admin-recovery').data)
        result=self.post(visitor,'/forgot-id',dict(recovery=code),page='/forgot-id')
        self.assertIn(b'Login ID recovered',result.data)
        self.assertIn(email.encode(),result.data)
        self.assertEqual(result.headers.get('Cache-Control'),'no-store')
        result=self.post(visitor,'/forgot-id',dict(recovery=recruiter_code),page='/forgot-id')
        self.assertIn(b'recruiter-recover@example.com',result.data)
        result=self.post(visitor,'/forgot-id',dict(recovery=secrets.token_urlsafe(24)),page='/forgot-id')
        self.assertNotIn(email.encode(),result.data)
        self.assertNotIn(b'Login ID recovered',result.data)
        invalid=self.post(visitor,'/forgot-password',dict(email='wrong@example.com',recovery=code,password='new-pass-2026',confirm='new-pass-2026'),page='/forgot-password')
        self.assertIn(b'Recovery code or email is incorrect',invalid.data)
        reset=self.post(visitor,'/forgot-password',dict(recovery=code,password='new-pass-2026',confirm='new-pass-2026'),page='/forgot-password')
        self.assertIn(b'Recovery code updated',reset.data)
        new_code=re.search(rb'class="recovery">([\w-]+)</div>',reset.data).group(1).decode()
        self.assertNotEqual(new_code,code)
        invalid=self.post(visitor,'/forgot-id',dict(recovery=code),page='/forgot-id')
        self.assertNotIn(email.encode(),invalid.data)
        old_reset=self.post(visitor,'/forgot-password',dict(recovery=code,password='other-pass-2026',confirm='other-pass-2026'),page='/forgot-password')
        self.assertIn(b'Recovery code or email is incorrect',old_reset.data)
        self.assertIn(email.encode(),self.post(visitor,'/forgot-id',dict(recovery=new_code),page='/forgot-id').data)
        self.assertEqual(self.login(self.candidate,email,password='new-pass-2026').status_code,302)
        regen=self.post(self.candidate,'/recovery-code',dict(password='new-pass-2026'),page='/profile')
        latest_code=re.search(rb'class="recovery">([\w-]+)</div>',regen.data).group(1).decode()
        self.assertNotIn(email.encode(),self.post(visitor,'/forgot-id',dict(recovery=new_code),page='/forgot-id').data)
        self.assertIn(email.encode(),self.post(visitor,'/forgot-id',dict(recovery=latest_code),page='/forgot-id').data)
        with self.app.extensions['cv_db']() as db:
            user=db.scalar(select(User).where(User.email==email))
            self.assertNotEqual(db.get(RecoveryLookup,user.id).digest,latest_code)
            user.active=False
            db.commit()
        self.assertNotIn(email.encode(),self.post(visitor,'/forgot-id',dict(recovery=latest_code),page='/forgot-id').data)

    def test_legacy_recovery_code_with_email(self):
        old=secrets.token_urlsafe(24)
        with self.app.extensions['cv_db']() as db:
            db.add(User(name='Legacy user',email='legacy@example.com',password=generate_password_hash('old-pass-2026'),
                        recovery=generate_password_hash(old)))
            db.commit()
        result=self.post(self.candidate,'/forgot-password',dict(email='legacy@example.com',recovery=old,password='new-pass-2026',confirm='new-pass-2026'),page='/forgot-password')
        self.assertIn(b'Recovery code updated',result.data)
        code=re.search(rb'class="recovery">([\w-]+)</div>',result.data).group(1).decode()
        self.assertIn(b'legacy@example.com',self.post(self.candidate,'/forgot-id',dict(recovery=code),page='/forgot-id').data)

    def test_validation_public_and_empty_pages(self):
        for path in ['/','/jobs','/login','/admin-login','/recruiter-login','/register','/forgot-password','/about','/contact','/skills','/health']:
            self.assertEqual(self.candidate.get(path).status_code,200,path)
        self.assertEqual(self.candidate.get('/admin/users').status_code,302)
        self.assertEqual(self.candidate.get('/jobs/123').status_code,404)
        self.assertEqual(self.candidate.post('/admin-login',data={'username':'portal-admin','password':'test-secret-admin-2026'}).status_code,400)
        self.register(self.candidate,'candidate@example.com')
        self.login(self.candidate,'candidate@example.com')
        for path in ['/dashboard','/profile','/applied-jobs','/resume-ai','/chatbot']:
            self.assertEqual(self.candidate.get(path).status_code,200,path)
        self.admin_login()
        for path in ['/manage-jobs','/applicants','/admin/users','/add-job']:
            self.assertEqual(self.admin.get(path).status_code,200,path)

if __name__=='__main__': unittest.main()
