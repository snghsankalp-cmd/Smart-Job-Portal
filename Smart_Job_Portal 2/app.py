"""CareerVerse — Flask job portal with independent candidate/recruiter/admin access."""
import os
import re
import secrets
import hmac
import hashlib
from datetime import datetime, timezone
from functools import wraps
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from flask import (Flask, abort, flash, g, redirect, render_template, request,
                   send_file, session, url_for)
from sqlalchemy import (Boolean, DateTime, ForeignKey, Integer, LargeBinary,
                        String, Text, UniqueConstraint, create_engine, event,
                        func, or_, select, update)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename
from docx import Document
from pypdf import PdfReader
from demo_jobs import DEMO_JOBS

ROOT = Path(__file__).resolve().parent
STATUSES = ('Applied', 'Under review', 'Shortlisted', 'Interview scheduled', 'Selected', 'Not selected', 'Withdrawn')
SKILLS = ('Python', 'SQL', 'HTML', 'CSS', 'JavaScript', 'Java', 'React', 'Flask',
          'Excel', 'Power BI', 'Communication', 'Customer service', 'Sales', 'Data analysis',
          'Machine learning', 'Git', 'C++', 'Linux', 'Networking', 'Teamwork', 'Problem solving')
JOB_TYPES = ('Full-time', 'Part-time', 'Internship', 'Contract')

def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)

class Base(DeclarativeBase):
    pass

class User(Base):
    __tablename__ = 'cv_users'
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(254), unique=True)
    password: Mapped[str] = mapped_column(String(512))
    recovery: Mapped[str] = mapped_column(String(512))
    role: Mapped[str] = mapped_column(String(20), default='candidate')
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    skills: Mapped[str] = mapped_column(Text, default='')
    phone: Mapped[str] = mapped_column(String(40), default='')
    bio: Mapped[str] = mapped_column(Text, default='')
    company: Mapped[str] = mapped_column(String(180), default='')
    resume_name: Mapped[str] = mapped_column(String(255), default='')
    resume_data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    resume_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created: Mapped[datetime] = mapped_column(DateTime, default=now)
    auth_version: Mapped[int] = mapped_column(Integer, default=0)

class RecoveryLookup(Base):
    """Index only the digest of a cryptographically random recovery code."""
    __tablename__ = 'cv_recovery_lookup'
    user_id: Mapped[int] = mapped_column(ForeignKey('cv_users.id'), primary_key=True)
    digest: Mapped[str] = mapped_column(String(64), unique=True)

class Job(Base):
    __tablename__ = 'cv_jobs'
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int | None] = mapped_column(ForeignKey('cv_users.id'), nullable=True)
    title: Mapped[str] = mapped_column(String(180))
    company: Mapped[str] = mapped_column(String(180))
    location: Mapped[str] = mapped_column(String(180))
    salary: Mapped[str] = mapped_column(String(100))
    job_type: Mapped[str] = mapped_column(String(40))
    description: Mapped[str] = mapped_column(Text)
    skills: Mapped[str] = mapped_column(Text, default='')
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    demo: Mapped[bool] = mapped_column(Boolean, default=False)
    created: Mapped[datetime] = mapped_column(DateTime, default=now)

class SeedVersion(Base):
    __tablename__ = "cv_seed_versions"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)

class Application(Base):
    __tablename__ = 'cv_applications'
    __table_args__ = (UniqueConstraint('candidate_id', 'job_id'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    candidate_id: Mapped[int] = mapped_column(ForeignKey('cv_users.id'))
    job_id: Mapped[int] = mapped_column(ForeignKey('cv_jobs.id'))
    status: Mapped[str] = mapped_column(String(40), default='Applied')
    note: Mapped[str] = mapped_column(Text, default='')
    resume_name: Mapped[str] = mapped_column(String(255), default='')
    resume_data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    created: Mapped[datetime] = mapped_column(DateTime, default=now)

def text_from_resume(name, data):
    if len(data) > 4 * 1024 * 1024:
        raise ValueError('Resume must be under 4 MB.')
    extension = Path(name).suffix.lower()
    try:
        if extension == '.pdf':
            if not data.startswith(b'%PDF-'):
                raise ValueError()
            pdf = PdfReader(BytesIO(data))
            if len(pdf.pages) > 30:
                raise ValueError()
            content = '\n'.join(page.extract_text() or '' for page in pdf.pages)
        elif extension == '.docx':
            with ZipFile(BytesIO(data)) as archive:
                if sum(item.file_size for item in archive.infolist()) > 30*1024*1024:
                    raise ValueError()
            doc = Document(BytesIO(data))
            content = '\n'.join(p.text for p in doc.paragraphs)
            content += '\n'.join(cell.text for table in doc.tables for row in table.rows for cell in row.cells)
        elif extension == '.txt':
            content = data.decode('utf-8')
        else:
            raise ValueError('Choose a PDF, DOCX or UTF-8 TXT file.')
    except Exception as e:
        raise ValueError('Could not read this resume. Use a readable PDF, DOCX or UTF-8 TXT file (maximum 30 PDF pages).') from e
    if not content.strip():
        raise ValueError('No text could be extracted. Scanned PDF images need OCR before uploading.')
    return content[:100_000]

def analyze_resume(content):
    text = content.lower()
    skills = [s for s in SKILLS if re.search(r'(?<!\w)'+re.escape(s.lower())+r'(?!\w)', text)]
    checks = [
        ('Contact details', bool(re.search(r'[\w.+-]+@[\w.-]+\.[a-z]{2,}', text)), 15, 'Include an email address.'),
        ('Education', bool(re.search(r'education|degree|bca|bachelor|university|college', text)), 15, 'Add an education section and qualifications.'),
        ('Projects or experience', bool(re.search(r'project|experience|internship|volunteer', text)), 20, 'Describe practical projects, internships or work experience honestly.'),
        ('Skills section', 'skill' in text, 15, 'List relevant technical and transferable skills.'),
        ('Achievement details', bool(re.search(r'\d+%|developed|improved|built|managed|created|implemented', text)), 15, 'Describe concrete achievements with accurate details.'),
        ('Readable length', 60 <= len(text.split()) <= 1200, 10, 'Aim for a clear, concise and informative resume.'),
        ('Professional summary', bool(re.search(r'summary|objective|profile', text)), 10, 'Add a short professional summary or career objective.'),
    ]
    return sum(weight for _, passed, weight, _ in checks if passed), skills, checks

def create_app(config=None):
    app = Flask(__name__)
    db_url = os.environ.get('DATABASE_URL') or 'sqlite:///' + str(ROOT / 'careerverse.db')
    if db_url.startswith('postgres://'):
        db_url = 'postgresql+psycopg://' + db_url[len('postgres://'):]
    elif db_url.startswith('postgresql://'):
        db_url = 'postgresql+psycopg://' + db_url[len('postgresql://'):]
    app.config.update(
        SECRET_KEY=os.getenv('SECRET_KEY') or secrets.token_hex(32),
        DB_URL=db_url,
        ADMIN_USERNAME=os.getenv('ADMIN_USERNAME','admin'),
        ADMIN_PASSWORD=os.getenv('ADMIN_PASSWORD',''),
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax',
        SESSION_COOKIE_SECURE=os.getenv('RENDER') == 'true',
        MAX_CONTENT_LENGTH=5*1024*1024, SEED_DEMO_JOBS=os.getenv('SEED_DEMO_JOBS','true').lower() == 'true',
    )
    if config:
        app.config.update(config)
    if os.getenv('RENDER') == 'true' and not os.getenv('SECRET_KEY'):
        raise RuntimeError('Set SECRET_KEY in Render environment variables.')
    if app.config['ADMIN_PASSWORD'] and len(app.config['ADMIN_PASSWORD']) < 12:
        raise RuntimeError('ADMIN_PASSWORD must be at least 12 characters.')
    admin_hash = generate_password_hash(app.config['ADMIN_PASSWORD']) if app.config['ADMIN_PASSWORD'] else None
    engine = create_engine(app.config['DB_URL'], pool_pre_ping=True)
    if engine.dialect.name == 'sqlite':
        @event.listens_for(engine, 'connect')
        def sqlite_setup(connection, record):
            cursor = connection.cursor()
            cursor.execute('PRAGMA foreign_keys=ON')
            cursor.close()
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    app.extensions['cv_db'] = factory
    with factory() as db:
        # Run the sample catalogue upgrade once, including for databases created
        # by the older four-listing release. Existing jobs and statuses stay intact.
        seed_key = 'demo_catalogue_20_v1'
        if app.config['SEED_DEMO_JOBS'] and not db.get(SeedVersion, seed_key):
            existing = set(db.execute(select(Job.title, Job.company).where(
                Job.demo == True, Job.owner_id.is_(None))).all())
            for title, company, location, salary, kind, description, skills in DEMO_JOBS:
                if (title, company) not in existing:
                    db.add(Job(title=title, company=company, location=location, salary=salary, job_type=kind,
                               description=description, skills=skills, demo=True))
            db.add(SeedVersion(key=seed_key))
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                # Another worker completed the same seed transaction.
                if not db.get(SeedVersion, seed_key):
                    raise

    @app.before_request
    def setup_request():
        g.db = factory()
        g.user = None
        if session.get('uid'):
            account = g.db.get(User, session['uid'])
            if account and account.active and account.role == session.get('role') and account.auth_version == session.get('auth_version'):
                g.user = account
            else:
                session.clear()
        if session.get('role') == 'admin' and (not admin_hash or session.get('admin_guard') != hmac.new(app.config['SECRET_KEY'].encode(), (app.config['ADMIN_USERNAME']+'\0'+app.config['ADMIN_PASSWORD']).encode(), 'sha256').hexdigest()):
            session.clear()
        if request.method == 'POST':
            expected = session.get('_csrf')
            supplied = request.form.get('_csrf', '')
            if not expected or not hmac.compare_digest(expected, supplied):
                abort(400, 'Invalid or expired form token. Refresh the page and try again.')

    @app.teardown_request
    def cleanup(_error):
        db = g.pop('db', None)
        if db:
            db.close()

    @app.context_processor
    def common():
        def csrf_token():
            if '_csrf' not in session:
                session['_csrf'] = secrets.token_urlsafe(32)
            return session['_csrf']
        return dict(current=g.user, role=session.get('role'), csrf_token=csrf_token, job_types=JOB_TYPES)

    @app.after_request
    def security_headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers['Content-Security-Policy'] = "default-src 'self'; style-src 'self'; img-src 'self' data:; form-action 'self'; frame-ancestors 'none'; base-uri 'self'"
        if session.get('role') or request.endpoint in {'login','admin_login','register','recruiter_login','recruiter_register','forgot_password','forgot_id','admin_recovery','recovery_code'}:
            response.headers['Cache-Control'] = 'no-store'
        return response

    def require(*roles):
        def decorate(fn):
            @wraps(fn)
            def wrapped(*args, **kwargs):
                role = session.get('role')
                if role not in roles:
                    if role:
                        abort(403)
                    flash('Please sign in to continue.', 'info')
                    return redirect(url_for('admin_login' if 'admin' in roles else 'recruiter_login' if roles == ('recruiter',) else 'login'))
                return fn(*args, **kwargs)
            return wrapped
        return decorate

    def field(key, max_length=200, required=True):
        value = request.form.get(key, '').strip()
        if (required and not value) or len(value) > max_length:
            raise ValueError(f'Enter a valid {key.replace("_", " ")} (up to {max_length} characters).')
        return value

    def form_error(err):
        g.db.rollback()
        flash(str(err), 'error')

    def count(model, *conditions):
        return g.db.scalar(select(func.count()).select_from(model).where(*conditions)) or 0

    def get_job(job_id):
        job = g.db.get(Job, job_id)
        if not job:
            abort(404)
        return job

    def owned_job(job_id):
        job = get_job(job_id)
        if session.get('role') != 'admin' and job.owner_id != g.user.id:
            abort(403)
        return job

    @app.get('/')
    def home():
        return render_template('index.html', job_count=count(Job, Job.active == True),
                               recent=g.db.scalars(select(Job).where(Job.active == True).order_by(Job.created.desc(), Job.id.desc()).limit(3)).all())

    def auth_register(account_role):
        if request.method == 'POST':
            try:
                name = field('name',120)
                email = field('email',254).lower()
                if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email):
                    raise ValueError('Enter a valid email address.')
                password = request.form.get('password','')
                if not 8 <= len(password) <= 128:
                    raise ValueError('Choose a password of 8–128 characters.')
                if password != request.form.get('confirm'):
                    raise ValueError('Passwords do not match.')
                company = field('company',180) if account_role == 'recruiter' else ''
                recovery = secrets.token_urlsafe(24)
                user = User(name=name, email=email, password=generate_password_hash(password),
                            recovery=generate_password_hash(recovery), role=account_role, company=company)
                g.db.add(user)
                g.db.flush()
                save_recovery_lookup(user.id, recovery)
                g.db.commit()
                return render_template('recovery_code.html', code=recovery, account_role=account_role, new=True)
            except IntegrityError:
                form_error('This email is already registered. Sign in instead.')
            except ValueError as e:
                form_error(e)
        return render_template('register.html', account_role=account_role)

    @app.route('/register', methods=['GET','POST'])
    def register():
        return auth_register('candidate')

    @app.route('/recruiter-register', methods=['GET','POST'])
    def recruiter_register():
        return auth_register('recruiter')

    def auth_login(account_role):
        if request.method == 'POST':
            email = request.form.get('email','').strip().lower()
            password = request.form.get('password','')
            user = g.db.scalar(select(User).where(User.email == email, User.role == account_role))
            if user and user.active and len(password) <= 128 and check_password_hash(user.password,password):
                session.clear()
                session.update(uid=user.id, role=user.role, auth_version=user.auth_version)
                session.permanent = request.form.get('remember') == 'yes'
                return redirect(url_for('dashboard' if account_role == 'candidate' else 'recruiter_dashboard'))
            flash('Invalid email or password, or account unavailable.', 'error')
        return render_template('login.html', account_role=account_role)

    @app.route('/login', methods=['GET','POST'])
    def login():
        return auth_login('candidate')

    @app.route('/recruiter-login', methods=['GET','POST'])
    def recruiter_login():
        return auth_login('recruiter')

    @app.route('/admin-login', methods=['GET','POST'])
    def admin_login():
        if request.method == 'POST':
            username = request.form.get('username','')
            password = request.form.get('password','')
            if admin_hash and hmac.compare_digest(username.encode('utf-8'), app.config['ADMIN_USERNAME'].encode('utf-8')) and len(password) <= 256 and check_password_hash(admin_hash,password):
                session.clear()
                admin_guard = hmac.new(app.config['SECRET_KEY'].encode(), (app.config['ADMIN_USERNAME']+'\0'+app.config['ADMIN_PASSWORD']).encode(), 'sha256').hexdigest()
                session.update(role='admin', admin_guard=admin_guard)
                return redirect(url_for('admin_dashboard'))
            flash('Invalid admin credentials or admin login is not configured.', 'error')
        return render_template('login.html', account_role='admin', admin_configured=bool(admin_hash))

    @app.post('/logout')
    def logout():
        session.clear()
        return redirect(url_for('home'))

    def recovery_digest(code):
        # 192 bits of random entropy: the digest is an index, not a password.
        return hashlib.sha256(code.encode('utf-8')).hexdigest()

    def save_recovery_lookup(user_id, code):
        item = g.db.get(RecoveryLookup, user_id)
        if item:
            item.digest = recovery_digest(code)
        else:
            g.db.add(RecoveryLookup(user_id=user_id, digest=recovery_digest(code)))

    def find_recovery_account(code, email=''):
        # Registration issues exactly 32 URL-safe characters. Reject malformed
        # input before querying or performing expensive password verification.
        if not re.fullmatch(r'[A-Za-z0-9_-]{32}', code) or len(email) > 254:
            return None
        account = g.db.scalar(select(User).join(RecoveryLookup, RecoveryLookup.user_id == User.id)
                              .where(RecoveryLookup.digest == recovery_digest(code)))
        if account and email and account.email != email:
            return None
        if not account and email:
            # Backward compatibility for the earlier release, whose code hash
            # was stored without a lookup index. Never scan all user hashes.
            account = g.db.scalar(select(User).where(User.email == email))
        if account and account.active and check_password_hash(account.recovery, code):
            return account
        return None

    @app.route('/forgot-id', methods=['GET','POST'])
    def forgot_id():
        if request.method == 'POST':
            code = request.form.get('recovery','').strip()
            account = find_recovery_account(code)
            if account:
                return render_template('recovered_id.html', email=account.email, account_role=account.role)
            flash('Recovery code is invalid or unavailable. If you registered using an older version, regenerate your code in your profile.', 'error')
        return render_template('forgot_id.html')

    @app.route('/forgot-password', methods=['GET','POST'])
    def forgot_password():
        if request.method == 'POST':
            email = request.form.get('email','').strip().lower()
            code = request.form.get('recovery','').strip()
            pw = request.form.get('password','')
            if not 8 <= len(pw) <= 128 or pw != request.form.get('confirm'):
                flash('Passwords must match and contain 8–128 characters.', 'error')
            else:
                account = find_recovery_account(code, email)
                if not account:
                    flash('Recovery code or email is incorrect.', 'error')
                else:
                    recovery = secrets.token_urlsafe(24)
                    # Compare the old hash in the UPDATE so the same code cannot
                    # be used twice even if two reset requests arrive together.
                    account_id, account_role = account.id, account.role
                    changed = g.db.execute(update(User).where(
                        User.id == account_id, User.recovery == account.recovery,
                        User.active == True).values(
                            password=generate_password_hash(pw),
                            recovery=generate_password_hash(recovery),
                            auth_version=User.auth_version+1))
                    if changed.rowcount != 1:
                        g.db.rollback()
                        flash('Recovery code expired. Try again with your current code.', 'error')
                    else:
                        save_recovery_lookup(account_id, recovery)
                        g.db.commit()
                        session.clear()
                        return render_template('recovery_code.html', code=recovery, account_role=account_role, new=False)
        return render_template('forgot.html')

    @app.get('/admin-recovery')
    def admin_recovery():
        # The owner recovers this privileged account through the hosting service;
        # no public route reads or changes the deployment's admin credentials.
        return render_template('admin_recovery.html')

    @app.post('/recovery-code')
    @require('candidate','recruiter')
    def recovery_code():
        if not check_password_hash(g.user.password, request.form.get('password','')[:129]):
            flash('Enter your current password to generate a new recovery code.', 'error')
            return redirect(url_for('profile'))
        code = secrets.token_urlsafe(24)
        user_id, account_role = g.user.id, g.user.role
        changed = g.db.execute(update(User).where(User.id == user_id,
            User.active == True, User.auth_version == session.get('auth_version'),
            User.recovery == g.user.recovery).values(recovery=generate_password_hash(code)))
        if changed.rowcount != 1:
            g.db.rollback()
            flash('Your account changed. Please sign in again and retry.', 'error')
            return redirect(url_for('profile'))
        save_recovery_lookup(user_id, code)
        g.db.commit()
        return render_template('recovery_code.html', code=code, account_role=account_role, new=False)

    @app.get('/dashboard')
    @require('candidate')
    def dashboard():
        apps = g.db.execute(select(Application, Job).join(Job, Application.job_id == Job.id).where(Application.candidate_id == g.user.id).order_by(Application.created.desc()).limit(5)).all()
        return render_template('dashboard.html', applications=apps, total=count(Application, Application.candidate_id == g.user.id),
                               pending=count(Application, Application.candidate_id == g.user.id, Application.status.in_(['Applied','Under review'])),
                               shortlisted=count(Application, Application.candidate_id == g.user.id, Application.status.in_(['Shortlisted','Interview scheduled','Selected'])),
                               recent=g.db.scalars(select(Job).where(Job.active == True).order_by(Job.created.desc()).limit(3)).all())

    @app.get('/jobs')
    def jobs():
        search = request.args.get('search','').strip()[:180]
        kind = request.args.get('type','')
        qry = select(Job).where(Job.active == True)
        if search:
            term = '%'+search+'%'
            qry = qry.where(or_(Job.title.ilike(term),Job.company.ilike(term),Job.location.ilike(term),Job.skills.ilike(term)))
        if kind in JOB_TYPES:
            qry = qry.where(Job.job_type == kind)
        return render_template('jobs.html', jobs=g.db.scalars(qry.order_by(Job.created.desc(), Job.id.desc())).all(), search=search, kind=kind)

    @app.get('/jobs/<int:job_id>')
    def job_detail(job_id):
        job = get_job(job_id)
        role = session.get('role')
        if not job.active and not (role == 'admin' or (g.user and job.owner_id == g.user.id)):
            abort(404)
        existing = g.db.scalar(select(Application).where(Application.job_id == job.id, Application.candidate_id == g.user.id)) if role == 'candidate' else None
        return render_template('job_detail.html', job=job, existing=existing)

    @app.post('/apply/<int:job_id>')
    @require('candidate')
    def apply_job(job_id):
        job = get_job(job_id)
        if not job.active:
            flash('This job is closed.', 'error')
            return redirect(url_for('jobs'))
        try:
            note = field('note',2000,False)
            existing = g.db.scalar(select(Application).where(Application.job_id == job.id, Application.candidate_id == g.user.id))
            if existing:
                raise ValueError('You already applied for this job.')
            g.db.add(Application(candidate_id=g.user.id, job_id=job.id, note=note, resume_name=g.user.resume_name, resume_data=g.user.resume_data))
            g.db.commit()
            flash('Application submitted successfully.', 'success')
            return redirect(url_for('applied_jobs'))
        except IntegrityError:
            form_error('You already applied for this job.')
        except ValueError as e:
            form_error(e)
        return redirect(url_for('job_detail',job_id=job.id))

    @app.get('/applied-jobs')
    @require('candidate')
    def applied_jobs():
        rows = g.db.execute(select(Application,Job).join(Job, Application.job_id == Job.id).where(Application.candidate_id == g.user.id).order_by(Application.created.desc())).all()
        return render_template('applied_jobs.html', applications=rows)

    @app.post('/applications/<int:application_id>/withdraw')
    @require('candidate')
    def withdraw_application(application_id):
        item = g.db.get(Application, application_id)
        if not item or item.candidate_id != g.user.id:
            abort(404)
        if item.status not in ['Selected','Not selected','Withdrawn']:
            item.status = 'Withdrawn'
            g.db.commit()
            flash('Application withdrawn.', 'success')
        return redirect(url_for('applied_jobs'))

    @app.route('/profile', methods=['GET','POST'])
    @require('candidate','recruiter')
    def profile():
        if request.method == 'POST':
            try:
                name=field('name',120)
                phone=field('phone',40,False)
                bio=field('bio',2500,False)
                skills=field('skills',1200,False)
                company=field('company',180) if g.user.role == 'recruiter' else ''
                file=request.files.get('resume')
                if file and file.filename and g.user.role == 'candidate':
                    name_safe=secure_filename(file.filename)
                    data=file.read(4*1024*1024+1)
                    content=text_from_resume(name_safe,data)
                    g.user.resume_name=name_safe
                    g.user.resume_data=data
                    g.user.resume_score=analyze_resume(content)[0]
                g.user.name=name; g.user.phone=phone; g.user.bio=bio; g.user.skills=skills; g.user.company=company
                g.db.commit()
                flash('Profile saved.', 'success')
                return redirect(url_for('profile'))
            except ValueError as e:
                form_error(e)
        return render_template('profile.html')

    @app.get('/profile/resume')
    @require('candidate')
    def download_resume():
        if not g.user.resume_data:
            abort(404)
        return send_file(BytesIO(g.user.resume_data), as_attachment=True, download_name=g.user.resume_name, mimetype='application/octet-stream')

    @app.route('/resume-ai', methods=['GET','POST'])
    @require('candidate')
    def resume_ai():
        result = None
        if request.method == 'POST':
            try:
                file=request.files.get('resume_file')
                if file and file.filename:
                    data=file.read(4*1024*1024+1)
                    name=secure_filename(file.filename)
                elif g.user.resume_data:
                    data=g.user.resume_data; name=g.user.resume_name
                else:
                    raise ValueError('Upload a resume to analyze.')
                result=analyze_resume(text_from_resume(name,data))
                g.user.resume_score=result[0]
                if request.form.get('save_resume') == 'yes':
                    g.user.resume_name=name; g.user.resume_data=data
                g.db.commit()
            except ValueError as e:
                form_error(e)
        return render_template('resume_ai.html', result=result)

    @app.route('/chatbot', methods=['GET','POST'])
    @require('candidate')
    def chatbot():
        msg=''; reply=''
        if request.method == 'POST':
            msg=request.form.get('msg','').strip()[:500]
            lower=msg.lower()
            if 'interview' in lower:
                reply='Prepare a short self-introduction, review the role, and practice STAR answers (Situation, Task, Action, Result) with real examples.'
            elif 'resume' in lower or 'cv' in lower or 'ats' in lower:
                reply='Use a readable layout, accurate education and skills, and role-specific achievements. Run Resume AI for a checklist of improvements.'
            elif 'salary' in lower:
                reply='Compensation depends on role, location, experience and employer. Compare the salary listed for each role; confirm the total package and benefits with the recruiter.'
            elif 'python' in lower or 'skill' in lower:
                reply='Start with Python or Excel depending on your target role, then learn SQL and build a small project. Visit Skill Development for a guided learning plan.'
            elif 'job' in lower or 'apply' in lower:
                reply='Open Jobs, filter by skill, location or type, and review the requirements. Apply only if interested, then track progress in My Applications.'
            elif 'hello' in lower or lower in ['hi','hey']:
                reply='Hello! I can give career tips on resumes, job searches, interviews, skills and salary expectations.'
            else:
                reply='Try asking about resumes, interviews, job applications, career skills or salary. I am a rule-based career guide, not a general AI model.'
        return render_template('chatbot.html', msg=msg, reply=reply)

    @app.get('/skills')
    def skills():
        return render_template('skills.html')

    @app.get('/admin-dashboard')
    @require('admin')
    def admin_dashboard():
        return render_template('staff_dashboard.html', title='Admin dashboard', stats=[
            ('Candidates',count(User,User.role=='candidate')), ('Recruiters',count(User,User.role=='recruiter')),
            ('Open jobs',count(Job,Job.active==True)), ('Applications',count(Application))])

    @app.get('/recruiter-dashboard')
    @require('recruiter')
    def recruiter_dashboard():
        return render_template('staff_dashboard.html', title='Recruiter dashboard', stats=[
            ('Your jobs',count(Job,Job.owner_id==g.user.id)), ('Open jobs',count(Job,Job.owner_id==g.user.id, Job.active==True)),
            ('Applications',g.db.scalar(select(func.count()).select_from(Application).join(Job, Application.job_id==Job.id).where(Job.owner_id==g.user.id)) or 0)])

    @app.route('/add-job', methods=['GET','POST'])
    @require('admin','recruiter')
    def add_job():
        return job_form(None)

    @app.route('/manage-jobs/<int:job_id>/edit', methods=['GET','POST'])
    @require('admin','recruiter')
    def edit_job(job_id):
        return job_form(owned_job(job_id))

    def job_form(job):
        if request.method == 'POST':
            try:
                values=dict(title=field('title',180),company=field('company',180),location=field('location',180),
                            salary=field('salary',100),job_type=field('job_type',40),description=field('description',10000),
                            skills=field('skills',1200,False),demo=request.form.get('demo')=='yes')
                if values['job_type'] not in JOB_TYPES:
                    raise ValueError('Choose a valid job type.')
                if job:
                    for key,value in values.items():
                        setattr(job,key,value)
                else:
                    g.db.add(Job(owner_id=g.user.id if g.user else None, **values))
                g.db.commit()
                flash('Job saved.', 'success')
                return redirect(url_for('manage_jobs'))
            except ValueError as e:
                form_error(e)
        return render_template('post_job.html', job=job)

    @app.get('/manage-jobs')
    @require('admin','recruiter')
    def manage_jobs():
        qry=select(Job)
        if g.user:
            qry=qry.where(Job.owner_id==g.user.id)
        return render_template('manage_jobs.html',jobs=g.db.scalars(qry.order_by(Job.created.desc())).all())

    @app.post('/manage-jobs/<int:job_id>/toggle')
    @require('admin','recruiter')
    def toggle_job(job_id):
        job=owned_job(job_id)
        job.active=not job.active
        g.db.commit()
        flash('Job reopened.' if job.active else 'Job closed. Applications retained.', 'success')
        return redirect(url_for('manage_jobs'))

    @app.get('/applicants')
    @require('admin','recruiter')
    def applicants():
        qry=select(Application,Job,User).join(Job,Application.job_id==Job.id).join(User, Application.candidate_id==User.id)
        if g.user:
            qry=qry.where(Job.owner_id==g.user.id)
        return render_template('applicants.html', rows=g.db.execute(qry.order_by(Application.created.desc())).all(), statuses=STATUSES[:-1])

    def owned_application(application_id):
        item=g.db.get(Application,application_id)
        if not item:
            abort(404)
        owned_job(item.job_id)
        return item

    @app.post('/applicants/<int:application_id>/status')
    @require('admin','recruiter')
    def update_status(application_id):
        item=owned_application(application_id)
        status=request.form.get('status','')
        if status not in STATUSES[:-1] or item.status=='Withdrawn':
            abort(400)
        item.status=status
        g.db.commit()
        flash('Application status updated.', 'success')
        return redirect(url_for('applicants'))

    @app.get('/applicants/<int:application_id>/resume')
    @require('admin','recruiter')
    def applicant_resume(application_id):
        item=owned_application(application_id)
        if not item.resume_data:
            abort(404)
        return send_file(BytesIO(item.resume_data), as_attachment=True, download_name=item.resume_name, mimetype='application/octet-stream')

    @app.get('/admin/users')
    @require('admin')
    def admin_users():
        return render_template('manage_users.html', users=g.db.scalars(select(User).order_by(User.created.desc())).all())

    @app.post('/admin/users/<int:user_id>/toggle')
    @require('admin')
    def toggle_user(user_id):
        user=g.db.get(User,user_id)
        if not user:
            abort(404)
        user.active=not user.active
        user.auth_version+=1
        g.db.commit()
        flash('Account enabled.' if user.active else 'Account disabled.', 'success')
        return redirect(url_for('admin_users'))

    @app.get('/about')
    def about():
        return render_template('about.html')

    @app.get('/contact')
    def contact():
        return render_template('contact.html', support=os.getenv('SUPPORT_EMAIL',''))

    @app.get('/health')
    def health():
        g.db.execute(select(1))
        return {'status':'ok'}

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def friendly_error(error):
        return render_template('error.html', code=error.code, message='This action is not available for your account.' if error.code==403 else 'The upload exceeds the allowed size.' if error.code==413 else error.description), error.code

    return app

app=create_app()
if __name__ == '__main__':
    app.run(host='127.0.0.1', port=int(os.getenv('PORT','5001')), debug=False)
