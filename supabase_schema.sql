-- Esquema PostgreSQL multiusuario + migración + políticas RLS para Oficina Automática en Supabase
-- Ejecuta este script una sola vez en Supabase -> SQL Editor (idempotente para instalaciones nuevas o existentes)

CREATE TABLE IF NOT EXISTS public.trazas (
    id TEXT PRIMARY KEY,
    user_id UUID REFERENCES auth.users(id) ON DELETE CASCADE DEFAULT auth.uid(),
    origen TEXT NOT NULL DEFAULT 'pipeline',
    archivo TEXT NOT NULL DEFAULT '',
    estado TEXT NOT NULL DEFAULT 'ok',
    categoria TEXT NOT NULL DEFAULT '',
    mensaje TEXT NOT NULL DEFAULT '',
    duracion_ms INTEGER NOT NULL DEFAULT 0,
    proveedor_ia TEXT NOT NULL DEFAULT '',
    pasos JSONB NOT NULL DEFAULT '[]'::jsonb,
    entradas_usadas JSONB NOT NULL DEFAULT '[]'::jsonb,
    factura_extraida JSONB,
    ruta_salida TEXT NOT NULL DEFAULT '',
    ruta_revision TEXT NOT NULL DEFAULT '',
    timestamp TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS public.gastos (
    id BIGSERIAL PRIMARY KEY,
    user_id UUID REFERENCES auth.users(id) ON DELETE CASCADE DEFAULT auth.uid(),
    fecha TEXT NOT NULL,
    proveedor TEXT NOT NULL,
    subtotal NUMERIC(12,2) NOT NULL DEFAULT 0,
    impuestos NUMERIC(12,2) NOT NULL DEFAULT 0,
    total NUMERIC(12,2) NOT NULL DEFAULT 0,
    archivo_origen TEXT NOT NULL DEFAULT '',
    hash TEXT NOT NULL DEFAULT '',
    categoria TEXT NOT NULL DEFAULT 'facturas',
    storage_bucket TEXT NOT NULL DEFAULT '',
    storage_path TEXT NOT NULL DEFAULT '',
    traza_id TEXT REFERENCES public.trazas(id) ON DELETE SET NULL,
    registrado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    actualizado_en TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.resumenes (
    id BIGSERIAL PRIMARY KEY,
    user_id UUID REFERENCES auth.users(id) ON DELETE CASCADE DEFAULT auth.uid(),
    nombre TEXT NOT NULL,
    titulo TEXT NOT NULL DEFAULT '',
    archivo_origen TEXT NOT NULL DEFAULT '',
    contenido TEXT NOT NULL DEFAULT '',
    estructurado JSONB NOT NULL DEFAULT '{}'::jsonb,
    tamano BIGINT NOT NULL DEFAULT 0,
    storage_bucket TEXT NOT NULL DEFAULT '',
    storage_path TEXT NOT NULL DEFAULT '',
    traza_id TEXT REFERENCES public.trazas(id) ON DELETE SET NULL,
    actualizado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_resumenes_user_nombre UNIQUE NULLS NOT DISTINCT (user_id, nombre)
);

CREATE TABLE IF NOT EXISTS public.pendientes_revision (
    id BIGSERIAL PRIMARY KEY,
    user_id UUID REFERENCES auth.users(id) ON DELETE CASCADE DEFAULT auth.uid(),
    nombre TEXT NOT NULL,
    tamano BIGINT NOT NULL DEFAULT 0,
    categoria TEXT NOT NULL DEFAULT 'revisar',
    motivo TEXT NOT NULL DEFAULT '',
    datos_sugeridos JSONB,
    estado TEXT NOT NULL DEFAULT 'pendiente',
    storage_bucket TEXT NOT NULL DEFAULT '',
    storage_path TEXT NOT NULL DEFAULT '',
    traza_id TEXT REFERENCES public.trazas(id) ON DELETE SET NULL,
    actualizado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_pendientes_user_nombre UNIQUE NULLS NOT DISTINCT (user_id, nombre)
);

CREATE TABLE IF NOT EXISTS public.acciones (
    id TEXT PRIMARY KEY,
    user_id UUID REFERENCES auth.users(id) ON DELETE CASCADE DEFAULT auth.uid(),
    tipo TEXT NOT NULL,
    titulo TEXT NOT NULL DEFAULT '',
    descripcion TEXT NOT NULL DEFAULT '',
    origen TEXT NOT NULL DEFAULT 'usuario',
    estado TEXT NOT NULL DEFAULT 'pendiente',
    reversible BOOLEAN NOT NULL DEFAULT FALSE,
    creada_en TEXT NOT NULL DEFAULT '',
    aplicada_en TEXT,
    deshecha_en TEXT,
    rechazada_en TEXT,
    motivo_rechazo TEXT,
    resumen_deshacer TEXT,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    previsualizacion JSONB NOT NULL DEFAULT '{}'::jsonb,
    entradas_usadas JSONB NOT NULL DEFAULT '[]'::jsonb,
    traza_id TEXT REFERENCES public.trazas(id) ON DELETE SET NULL,
    gasto_id BIGINT REFERENCES public.gastos(id) ON DELETE SET NULL,
    resumen_nombre TEXT,
    pendiente_nombre TEXT,
    snapshot_deshacer JSONB
);

-- ── Migración idempotente para instalaciones previas sin user_id ──────────────
ALTER TABLE public.trazas ADD COLUMN IF NOT EXISTS user_id UUID REFERENCES auth.users(id) ON DELETE CASCADE DEFAULT auth.uid();
ALTER TABLE public.gastos ADD COLUMN IF NOT EXISTS user_id UUID REFERENCES auth.users(id) ON DELETE CASCADE DEFAULT auth.uid();
ALTER TABLE public.resumenes ADD COLUMN IF NOT EXISTS user_id UUID REFERENCES auth.users(id) ON DELETE CASCADE DEFAULT auth.uid();
ALTER TABLE public.pendientes_revision ADD COLUMN IF NOT EXISTS user_id UUID REFERENCES auth.users(id) ON DELETE CASCADE DEFAULT auth.uid();
ALTER TABLE public.acciones ADD COLUMN IF NOT EXISTS user_id UUID REFERENCES auth.users(id) ON DELETE CASCADE DEFAULT auth.uid();

ALTER TABLE public.gastos ADD COLUMN IF NOT EXISTS traza_id TEXT;
ALTER TABLE public.resumenes ADD COLUMN IF NOT EXISTS traza_id TEXT;
ALTER TABLE public.acciones ADD COLUMN IF NOT EXISTS gasto_id BIGINT;
ALTER TABLE public.acciones ADD COLUMN IF NOT EXISTS resumen_nombre TEXT;
ALTER TABLE public.acciones ADD COLUMN IF NOT EXISTS pendiente_nombre TEXT;

DO $$
DECLARE
    r RECORD;
BEGIN
    -- Eliminar FKs antiguas de acciones -> resumenes(nombre) / pendientes_revision(nombre)
    FOR r IN
        SELECT conname
        FROM pg_constraint
        WHERE conrelid = 'public.acciones'::regclass
          AND contype = 'f'
          AND confrelid IN ('public.resumenes'::regclass, 'public.pendientes_revision'::regclass)
    LOOP
        EXECUTE format('ALTER TABLE public.acciones DROP CONSTRAINT IF EXISTS %I', r.conname);
    END LOOP;

    -- Migrar PK de resumenes desde (nombre) a (id) + UNIQUE (user_id, nombre)
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'resumenes' AND column_name = 'id'
    ) THEN
        ALTER TABLE public.resumenes DROP CONSTRAINT IF EXISTS resumenes_pkey;
        ALTER TABLE public.resumenes ADD COLUMN id BIGSERIAL;
        ALTER TABLE public.resumenes ADD PRIMARY KEY (id);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_resumenes_user_nombre') THEN
        ALTER TABLE public.resumenes ADD CONSTRAINT uq_resumenes_user_nombre UNIQUE NULLS NOT DISTINCT (user_id, nombre);
    END IF;

    -- Migrar PK de pendientes_revision desde (nombre) a (id) + UNIQUE (user_id, nombre)
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'pendientes_revision' AND column_name = 'id'
    ) THEN
        ALTER TABLE public.pendientes_revision DROP CONSTRAINT IF EXISTS pendientes_revision_pkey;
        ALTER TABLE public.pendientes_revision ADD COLUMN id BIGSERIAL;
        ALTER TABLE public.pendientes_revision ADD PRIMARY KEY (id);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_pendientes_user_nombre') THEN
        ALTER TABLE public.pendientes_revision ADD CONSTRAINT uq_pendientes_user_nombre UNIQUE NULLS NOT DISTINCT (user_id, nombre);
    END IF;

    -- Llaves foráneas principales
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_gastos_traza') THEN
        ALTER TABLE public.gastos ADD CONSTRAINT fk_gastos_traza FOREIGN KEY (traza_id) REFERENCES public.trazas(id) ON DELETE SET NULL;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_resumenes_traza') THEN
        ALTER TABLE public.resumenes ADD CONSTRAINT fk_resumenes_traza FOREIGN KEY (traza_id) REFERENCES public.trazas(id) ON DELETE SET NULL;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_pendientes_traza') THEN
        ALTER TABLE public.pendientes_revision ADD CONSTRAINT fk_pendientes_traza FOREIGN KEY (traza_id) REFERENCES public.trazas(id) ON DELETE SET NULL;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_acciones_traza') THEN
        ALTER TABLE public.acciones ADD CONSTRAINT fk_acciones_traza FOREIGN KEY (traza_id) REFERENCES public.trazas(id) ON DELETE SET NULL;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_acciones_gasto') THEN
        ALTER TABLE public.acciones ADD CONSTRAINT fk_acciones_gasto FOREIGN KEY (gasto_id) REFERENCES public.gastos(id) ON DELETE SET NULL;
    END IF;
END $$;

-- ── Índices por usuario ───────────────────────────────────────────────────────
CREATE INDEX IF NOT EXISTS idx_trazas_archivo ON public.trazas(archivo);
CREATE INDEX IF NOT EXISTS idx_trazas_user_ts ON public.trazas(user_id, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_gastos_hash ON public.gastos(hash);
CREATE INDEX IF NOT EXISTS idx_gastos_fecha ON public.gastos(fecha);
CREATE INDEX IF NOT EXISTS idx_gastos_user_id ON public.gastos(user_id, id);
CREATE INDEX IF NOT EXISTS idx_resumenes_user_nombre ON public.resumenes(user_id, nombre);
CREATE INDEX IF NOT EXISTS idx_pendientes_user_estado ON public.pendientes_revision(user_id, estado, nombre);
CREATE INDEX IF NOT EXISTS idx_acciones_user_creada ON public.acciones(user_id, creada_en DESC);

-- ── Políticas RLS por usuario en las 5 tablas ─────────────────────────────────
ALTER TABLE public.trazas ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.gastos ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.resumenes ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pendientes_revision ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.acciones ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "trazas_select_own" ON public.trazas;
CREATE POLICY "trazas_select_own" ON public.trazas FOR SELECT TO authenticated USING (auth.uid() = user_id);
DROP POLICY IF EXISTS "trazas_insert_own" ON public.trazas;
CREATE POLICY "trazas_insert_own" ON public.trazas FOR INSERT TO authenticated WITH CHECK (auth.uid() = user_id);
DROP POLICY IF EXISTS "trazas_update_own" ON public.trazas;
CREATE POLICY "trazas_update_own" ON public.trazas FOR UPDATE TO authenticated USING (auth.uid() = user_id) WITH CHECK (auth.uid() = user_id);
DROP POLICY IF EXISTS "trazas_delete_own" ON public.trazas;
CREATE POLICY "trazas_delete_own" ON public.trazas FOR DELETE TO authenticated USING (auth.uid() = user_id);

DROP POLICY IF EXISTS "gastos_select_own" ON public.gastos;
CREATE POLICY "gastos_select_own" ON public.gastos FOR SELECT TO authenticated USING (auth.uid() = user_id);
DROP POLICY IF EXISTS "gastos_insert_own" ON public.gastos;
CREATE POLICY "gastos_insert_own" ON public.gastos FOR INSERT TO authenticated WITH CHECK (auth.uid() = user_id);
DROP POLICY IF EXISTS "gastos_update_own" ON public.gastos;
CREATE POLICY "gastos_update_own" ON public.gastos FOR UPDATE TO authenticated USING (auth.uid() = user_id) WITH CHECK (auth.uid() = user_id);
DROP POLICY IF EXISTS "gastos_delete_own" ON public.gastos;
CREATE POLICY "gastos_delete_own" ON public.gastos FOR DELETE TO authenticated USING (auth.uid() = user_id);

DROP POLICY IF EXISTS "resumenes_select_own" ON public.resumenes;
CREATE POLICY "resumenes_select_own" ON public.resumenes FOR SELECT TO authenticated USING (auth.uid() = user_id);
DROP POLICY IF EXISTS "resumenes_insert_own" ON public.resumenes;
CREATE POLICY "resumenes_insert_own" ON public.resumenes FOR INSERT TO authenticated WITH CHECK (auth.uid() = user_id);
DROP POLICY IF EXISTS "resumenes_update_own" ON public.resumenes;
CREATE POLICY "resumenes_update_own" ON public.resumenes FOR UPDATE TO authenticated USING (auth.uid() = user_id) WITH CHECK (auth.uid() = user_id);
DROP POLICY IF EXISTS "resumenes_delete_own" ON public.resumenes;
CREATE POLICY "resumenes_delete_own" ON public.resumenes FOR DELETE TO authenticated USING (auth.uid() = user_id);

DROP POLICY IF EXISTS "pendientes_select_own" ON public.pendientes_revision;
CREATE POLICY "pendientes_select_own" ON public.pendientes_revision FOR SELECT TO authenticated USING (auth.uid() = user_id);
DROP POLICY IF EXISTS "pendientes_insert_own" ON public.pendientes_revision;
CREATE POLICY "pendientes_insert_own" ON public.pendientes_revision FOR INSERT TO authenticated WITH CHECK (auth.uid() = user_id);
DROP POLICY IF EXISTS "pendientes_update_own" ON public.pendientes_revision;
CREATE POLICY "pendientes_update_own" ON public.pendientes_revision FOR UPDATE TO authenticated USING (auth.uid() = user_id) WITH CHECK (auth.uid() = user_id);
DROP POLICY IF EXISTS "pendientes_delete_own" ON public.pendientes_revision;
CREATE POLICY "pendientes_delete_own" ON public.pendientes_revision FOR DELETE TO authenticated USING (auth.uid() = user_id);

DROP POLICY IF EXISTS "acciones_select_own" ON public.acciones;
CREATE POLICY "acciones_select_own" ON public.acciones FOR SELECT TO authenticated USING (auth.uid() = user_id);
DROP POLICY IF EXISTS "acciones_insert_own" ON public.acciones;
CREATE POLICY "acciones_insert_own" ON public.acciones FOR INSERT TO authenticated WITH CHECK (auth.uid() = user_id);
DROP POLICY IF EXISTS "acciones_update_own" ON public.acciones;
CREATE POLICY "acciones_update_own" ON public.acciones FOR UPDATE TO authenticated USING (auth.uid() = user_id) WITH CHECK (auth.uid() = user_id);
DROP POLICY IF EXISTS "acciones_delete_own" ON public.acciones;
CREATE POLICY "acciones_delete_own" ON public.acciones FOR DELETE TO authenticated USING (auth.uid() = user_id);

-- ── Bucket privado y políticas RLS por carpeta de usuario en Storage ──────────
INSERT INTO storage.buckets (id, name, public)
VALUES ('oficina-automatica', 'oficina-automatica', false)
ON CONFLICT (id) DO NOTHING;

DO $$
BEGIN
    BEGIN
        ALTER TABLE storage.objects ENABLE ROW LEVEL SECURITY;
    EXCEPTION WHEN insufficient_privilege THEN
        NULL;
    END;

    DROP POLICY IF EXISTS "storage_select_own" ON storage.objects;
    CREATE POLICY "storage_select_own" ON storage.objects
        FOR SELECT TO authenticated
        USING (
            bucket_id = 'oficina-automatica'
            AND (storage.foldername(name))[1] = auth.uid()::text
        );

    DROP POLICY IF EXISTS "storage_insert_own" ON storage.objects;
    CREATE POLICY "storage_insert_own" ON storage.objects
        FOR INSERT TO authenticated
        WITH CHECK (
            bucket_id = 'oficina-automatica'
            AND (storage.foldername(name))[1] = auth.uid()::text
        );

    DROP POLICY IF EXISTS "storage_update_own" ON storage.objects;
    CREATE POLICY "storage_update_own" ON storage.objects
        FOR UPDATE TO authenticated
        USING (
            bucket_id = 'oficina-automatica'
            AND (storage.foldername(name))[1] = auth.uid()::text
        )
        WITH CHECK (
            bucket_id = 'oficina-automatica'
            AND (storage.foldername(name))[1] = auth.uid()::text
        );

    DROP POLICY IF EXISTS "storage_delete_own" ON storage.objects;
    CREATE POLICY "storage_delete_own" ON storage.objects
        FOR DELETE TO authenticated
        USING (
            bucket_id = 'oficina-automatica'
            AND (storage.foldername(name))[1] = auth.uid()::text
        );
END $$;
