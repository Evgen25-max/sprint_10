-- Фильмы (сид, ~100k записей)
CREATE TABLE IF NOT EXISTS films (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    title TEXT NOT NULL,
    rating NUMERIC(3,1)
);

-- Пользователи (сид, ~500k)
CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    login TEXT NOT NULL UNIQUE
);

-- Лайки: один пользователь — один лайк на фильм
CREATE TABLE IF NOT EXISTS likes (
    user_id UUID NOT NULL REFERENCES users(id),
    film_id UUID NOT NULL REFERENCES films(id),
    score  SMALLINT NOT NULL CHECK (score BETWEEN 0 AND 10),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, film_id)
);

CREATE INDEX IF NOT EXISTS idx_likes_film_id ON likes (film_id);
CREATE INDEX IF NOT EXISTS idx_likes_user_created ON likes (user_id, created_at DESC);

-- Рецензии
CREATE TABLE IF NOT EXISTS reviews (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id),
    film_id UUID NOT NULL REFERENCES films(id),
    text TEXT NOT NULL,
    likes_count INT NOT NULL DEFAULT 0,
    dislikes_count INT NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, film_id)
);


CREATE INDEX IF NOT EXISTS idx_reviews_film_created ON reviews (film_id, created_at DESC);

-- Закладки
CREATE TABLE IF NOT EXISTS bookmarks (
    user_id UUID NOT NULL REFERENCES users(id),
    film_id UUID NOT NULL REFERENCES films(id),
    added_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, film_id)
);

CREATE INDEX IF NOT EXISTS idx_bookmarks_film_id ON bookmarks (film_id);
CREATE INDEX IF NOT EXISTS idx_bookmarks_user_added ON bookmarks (user_id, added_at DESC);

-- Составной индекс для агрегаций по film_id
CREATE INDEX IF NOT EXISTS ix_likes_film_score ON likes (film_id, score);

