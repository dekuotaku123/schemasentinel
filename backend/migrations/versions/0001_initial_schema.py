"""initial schema

Revision ID: 0001
Revises: none
Create Date: 2026-12-14 13:08:33.657103
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0001'
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('repositories',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('path', sa.String(length=1024), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('exclude_patterns', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('file_summary', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('last_scanned_at', sa.DateTime(timezone=True), nullable=True),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_repositories')),
    sa.UniqueConstraint('path', name=op.f('uq_repositories_path'))
    )
    op.create_table('analyses',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('status', sa.String(length=32), nullable=False),
    sa.Column('mode', sa.String(length=16), nullable=True),
    sa.Column('repository_id', sa.Uuid(), nullable=True),
    sa.Column('pg_major', sa.Integer(), nullable=True),
    sa.Column('baseline_revision', sa.String(length=200), nullable=True),
    sa.Column('options', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('static_state', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('dependency_graph', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('overall_severity', sa.String(length=16), nullable=True),
    sa.Column('overall_score', sa.Integer(), nullable=True),
    sa.Column('report', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('report_source', sa.String(length=16), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("status in ('CREATED','PARSED','DEPENDENCIES_ANALYZED','ASSESSED','TESTED','INVESTIGATED','FAILED')", name=op.f('ck_analyses_status')),
    sa.ForeignKeyConstraint(['repository_id'], ['repositories.id'], name=op.f('fk_analyses_repository_id_repositories'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_analyses'))
    )
    op.create_index('ix_analyses_created_at', 'analyses', ['created_at'], unique=False)
    op.create_index('ix_analyses_status', 'analyses', ['status'], unique=False)
    op.create_table('agent_events',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('analysis_id', sa.Uuid(), nullable=False),
    sa.Column('job_id', sa.Uuid(), nullable=True),
    sa.Column('seq', sa.Integer(), nullable=False),
    sa.Column('ts', sa.DateTime(timezone=True), nullable=False),
    sa.Column('event_type', sa.String(length=16), nullable=False),
    sa.Column('node', sa.String(length=48), nullable=True),
    sa.Column('tool', sa.String(length=80), nullable=True),
    sa.Column('status', sa.String(length=16), nullable=True),
    sa.Column('summary', sa.Text(), nullable=True),
    sa.Column('data', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.ForeignKeyConstraint(['analysis_id'], ['analyses.id'], name=op.f('fk_agent_events_analysis_id_analyses'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_agent_events'))
    )
    op.create_index('ix_agent_events_analysis_seq', 'agent_events', ['analysis_id', 'seq'], unique=False)
    op.create_table('code_dependencies',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('analysis_id', sa.Uuid(), nullable=False),
    sa.Column('dep_id', sa.String(length=80), nullable=False),
    sa.Column('file', sa.String(length=1024), nullable=False),
    sa.Column('line', sa.Integer(), nullable=True),
    sa.Column('kind', sa.String(length=32), nullable=True),
    sa.Column('table_name', sa.String(length=200), nullable=True),
    sa.Column('column_name', sa.String(length=200), nullable=True),
    sa.Column('function', sa.String(length=400), nullable=True),
    sa.Column('confidence', sa.String(length=16), nullable=True),
    sa.Column('snippet', sa.Text(), nullable=True),
    sa.Column('data', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.ForeignKeyConstraint(['analysis_id'], ['analyses.id'], name=op.f('fk_code_dependencies_analysis_id_analyses'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_code_dependencies'))
    )
    op.create_index('ix_code_dependencies_lookup', 'code_dependencies', ['analysis_id', 'table_name', 'column_name'], unique=False)
    op.create_table('code_files',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('analysis_id', sa.Uuid(), nullable=False),
    sa.Column('path', sa.String(length=1024), nullable=False),
    sa.Column('sha256', sa.String(length=64), nullable=True),
    sa.Column('size', sa.BigInteger(), nullable=True),
    sa.Column('parse_status', sa.String(length=24), nullable=True),
    sa.ForeignKeyConstraint(['analysis_id'], ['analyses.id'], name=op.f('fk_code_files_analysis_id_analyses'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_code_files')),
    sa.UniqueConstraint('analysis_id', 'path', name='uq_code_files_analysis_path')
    )
    op.create_table('compatibility_tests',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('analysis_id', sa.Uuid(), nullable=False),
    sa.Column('status', sa.String(length=24), nullable=False),
    sa.Column('backend', sa.String(length=16), nullable=True),
    sa.Column('server_version', sa.String(length=64), nullable=True),
    sa.Column('data_provenance', sa.String(length=16), nullable=True),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('summary', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('notes', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['analysis_id'], ['analyses.id'], name=op.f('fk_compatibility_tests_analysis_id_analyses'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_compatibility_tests'))
    )
    op.create_index('ix_compat_tests_analysis', 'compatibility_tests', ['analysis_id', 'created_at'], unique=False)
    op.create_table('findings',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('analysis_id', sa.Uuid(), nullable=False),
    sa.Column('finding_id', sa.String(length=64), nullable=False),
    sa.Column('rule_id', sa.String(length=16), nullable=False),
    sa.Column('rule_name', sa.String(length=200), nullable=False),
    sa.Column('severity', sa.String(length=16), nullable=False),
    sa.Column('risk_category', sa.String(length=64), nullable=False),
    sa.Column('schema_object', sa.String(length=400), nullable=False),
    sa.Column('description', sa.Text(), nullable=False),
    sa.Column('score', sa.Integer(), nullable=False),
    sa.Column('compatibility_status', sa.String(length=16), nullable=False),
    sa.Column('verification_status', sa.String(length=32), nullable=False),
    sa.Column('migration_file', sa.String(length=255), nullable=True),
    sa.Column('statement_index', sa.Integer(), nullable=True),
    sa.Column('line', sa.Integer(), nullable=True),
    sa.Column('affected_files', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('affected_functions', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('source_locations', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('detail', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("severity in ('CRITICAL','HIGH','MEDIUM','LOW','INFORMATIONAL','UNVERIFIED')", name=op.f('ck_findings_severity')),
    sa.ForeignKeyConstraint(['analysis_id'], ['analyses.id'], name=op.f('fk_findings_analysis_id_analyses'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_findings')),
    sa.UniqueConstraint('analysis_id', 'finding_id', name='uq_findings_analysis_finding')
    )
    op.create_index('ix_findings_analysis_sev', 'findings', ['analysis_id', 'severity'], unique=False)
    op.create_table('jobs',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('analysis_id', sa.Uuid(), nullable=False),
    sa.Column('kind', sa.String(length=24), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('params', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('result', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("status in ('QUEUED','RUNNING','SUCCEEDED','FAILED','TIMED_OUT')", name=op.f('ck_jobs_status')),
    sa.ForeignKeyConstraint(['analysis_id'], ['analyses.id'], name=op.f('fk_jobs_analysis_id_analyses'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_jobs'))
    )
    op.create_index('ix_jobs_analysis', 'jobs', ['analysis_id', 'created_at'], unique=False)
    op.create_table('migrations',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('analysis_id', sa.Uuid(), nullable=False),
    sa.Column('ordinal', sa.Integer(), nullable=False),
    sa.Column('filename', sa.String(length=255), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=True),
    sa.Column('identifier', sa.String(length=255), nullable=True),
    sa.Column('parent_identifier', sa.String(length=255), nullable=True),
    sa.Column('source', sa.String(length=24), nullable=False),
    sa.Column('sha256', sa.String(length=64), nullable=True),
    sa.Column('content', sa.Text(), nullable=False),
    sa.Column('statement_count', sa.Integer(), nullable=True),
    sa.Column('affected_tables', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('errors', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('unsupported', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['analysis_id'], ['analyses.id'], name=op.f('fk_migrations_analysis_id_analyses'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_migrations')),
    sa.UniqueConstraint('analysis_id', 'filename', name='uq_migrations_analysis_filename'),
    sa.UniqueConstraint('analysis_id', 'ordinal', name='uq_migrations_analysis_ordinal')
    )
    op.create_table('schemas',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('analysis_id', sa.Uuid(), nullable=False),
    sa.Column('kind', sa.String(length=24), nullable=False),
    sa.Column('source', sa.String(length=24), nullable=True),
    sa.Column('sql_text', sa.Text(), nullable=True),
    sa.Column('model', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("kind in ('BASELINE','PROPOSED','SANDBOX_BEFORE','SANDBOX_AFTER','SYNTHETIC_DATA')", name=op.f('ck_schemas_kind')),
    sa.ForeignKeyConstraint(['analysis_id'], ['analyses.id'], name=op.f('fk_schemas_analysis_id_analyses'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_schemas')),
    sa.UniqueConstraint('analysis_id', 'kind', name='uq_schemas_analysis_kind')
    )
    op.create_table('evidence',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('finding_pk', sa.Uuid(), nullable=False),
    sa.Column('analysis_id', sa.Uuid(), nullable=False),
    sa.Column('evidence_id', sa.String(length=32), nullable=False),
    sa.Column('finding_id', sa.String(length=64), nullable=False),
    sa.Column('type', sa.String(length=24), nullable=False),
    sa.Column('reference', sa.String(length=1024), nullable=False),
    sa.Column('line', sa.Integer(), nullable=True),
    sa.Column('statement', sa.Text(), nullable=True),
    sa.Column('schema_object', sa.String(length=400), nullable=True),
    sa.Column('verification_result', sa.String(length=16), nullable=False),
    sa.Column('detail', sa.Text(), nullable=True),
    sa.Column('extra', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.ForeignKeyConstraint(['analysis_id'], ['analyses.id'], name=op.f('fk_evidence_analysis_id_analyses'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['finding_pk'], ['findings.id'], name=op.f('fk_evidence_finding_pk_findings'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_evidence'))
    )
    op.create_index('ix_evidence_analysis_type', 'evidence', ['analysis_id', 'type'], unique=False)
    op.create_index('ix_evidence_finding', 'evidence', ['finding_pk'], unique=False)
    op.create_table('migration_statements',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('migration_id', sa.Uuid(), nullable=False),
    sa.Column('analysis_id', sa.Uuid(), nullable=False),
    sa.Column('idx', sa.Integer(), nullable=False),
    sa.Column('line_start', sa.Integer(), nullable=True),
    sa.Column('line_end', sa.Integer(), nullable=True),
    sa.Column('operation', sa.String(length=64), nullable=True),
    sa.Column('parse_status', sa.String(length=24), nullable=True),
    sa.Column('sql', sa.Text(), nullable=False),
    sa.Column('objects', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.ForeignKeyConstraint(['analysis_id'], ['analyses.id'], name=op.f('fk_migration_statements_analysis_id_analyses'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['migration_id'], ['migrations.id'], name=op.f('fk_migration_statements_migration_id_migrations'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_migration_statements'))
    )
    op.create_index('ix_migration_statements_analysis', 'migration_statements', ['analysis_id', 'idx'], unique=False)
    op.create_table('recommendations',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('analysis_id', sa.Uuid(), nullable=False),
    sa.Column('finding_pk', sa.Uuid(), nullable=True),
    sa.Column('finding_id', sa.String(length=64), nullable=True),
    sa.Column('summary', sa.Text(), nullable=False),
    sa.Column('steps', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('safer_sql', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('rollback_notes', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.ForeignKeyConstraint(['analysis_id'], ['analyses.id'], name=op.f('fk_recommendations_analysis_id_analyses'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['finding_pk'], ['findings.id'], name=op.f('fk_recommendations_finding_pk_findings'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_recommendations'))
    )
    op.create_index('ix_recommendations_analysis', 'recommendations', ['analysis_id'], unique=False)
    op.create_table('schema_objects',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('schema_id', sa.Uuid(), nullable=False),
    sa.Column('analysis_id', sa.Uuid(), nullable=False),
    sa.Column('object_type', sa.String(length=24), nullable=False),
    sa.Column('qname', sa.String(length=400), nullable=False),
    sa.Column('parent_qname', sa.String(length=400), nullable=True),
    sa.Column('definition', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.ForeignKeyConstraint(['analysis_id'], ['analyses.id'], name=op.f('fk_schema_objects_analysis_id_analyses'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['schema_id'], ['schemas.id'], name=op.f('fk_schema_objects_schema_id_schemas'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_schema_objects'))
    )
    op.create_index('ix_schema_objects_schema', 'schema_objects', ['schema_id', 'object_type', 'qname'], unique=False)
    op.create_table('test_results',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('test_id', sa.Uuid(), nullable=False),
    sa.Column('seq', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=24), nullable=False),
    sa.Column('reference', sa.String(length=1024), nullable=True),
    sa.Column('status', sa.String(length=32), nullable=False),
    sa.Column('sqlstate', sa.String(length=8), nullable=True),
    sa.Column('message', sa.Text(), nullable=True),
    sa.Column('detail', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.ForeignKeyConstraint(['test_id'], ['compatibility_tests.id'], name=op.f('fk_test_results_test_id_compatibility_tests'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_test_results'))
    )
    op.create_index('ix_test_results_test', 'test_results', ['test_id', 'seq'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_test_results_test', table_name='test_results')
    op.drop_table('test_results')
    op.drop_index('ix_schema_objects_schema', table_name='schema_objects')
    op.drop_table('schema_objects')
    op.drop_index('ix_recommendations_analysis', table_name='recommendations')
    op.drop_table('recommendations')
    op.drop_index('ix_migration_statements_analysis', table_name='migration_statements')
    op.drop_table('migration_statements')
    op.drop_index('ix_evidence_finding', table_name='evidence')
    op.drop_index('ix_evidence_analysis_type', table_name='evidence')
    op.drop_table('evidence')
    op.drop_table('schemas')
    op.drop_table('migrations')
    op.drop_index('ix_jobs_analysis', table_name='jobs')
    op.drop_table('jobs')
    op.drop_index('ix_findings_analysis_sev', table_name='findings')
    op.drop_table('findings')
    op.drop_index('ix_compat_tests_analysis', table_name='compatibility_tests')
    op.drop_table('compatibility_tests')
    op.drop_table('code_files')
    op.drop_index('ix_code_dependencies_lookup', table_name='code_dependencies')
    op.drop_table('code_dependencies')
    op.drop_index('ix_agent_events_analysis_seq', table_name='agent_events')
    op.drop_table('agent_events')
    op.drop_index('ix_analyses_status', table_name='analyses')
    op.drop_index('ix_analyses_created_at', table_name='analyses')
    op.drop_table('analyses')
    op.drop_table('repositories')
