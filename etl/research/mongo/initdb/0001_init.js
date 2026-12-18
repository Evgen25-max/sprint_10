
db.createCollection('likes');
db.createCollection('reviews');
db.createCollection('bookmarks');

db.likes.createIndex({ user_id: 1, film_id: 1 }, { unique: true });
db.likes.createIndex({ film_id: 1 });
db.likes.createIndex({ user_id: 1, created_at: -1 });

db.reviews.createIndex({ user_id: 1, film_id: 1 }, { unique: true });
db.reviews.createIndex({ film_id: 1, created_at: -1 });

db.bookmarks.createIndex({ user_id: 1, film_id: 1 }, { unique: true });
