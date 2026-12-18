-- SYNTHETIC demonstration data. Every name and address is invented (example.test is a reserved, non-routable domain).
-- It is deliberately imperfect so that some migrations fail against it:
--   * three e-mail addresses appear twice                (a UNIQUE constraint on users.email cannot be added)
--   * two audit_log rows point at users that do not exist (a foreign key on audit_log.user_id cannot be added)
--   * several orders.notes values are longer than 40 characters (narrowing the column truncates data)
-- This is NOT production data and no result obtained from it says anything about a real system.

INSERT INTO users (email, full_name, bio) VALUES
  ('alex.rivera@example.test',  'Alex Rivera',   'Collects vintage keyboards.'),
  ('blake.chen@example.test',   'Blake Chen',    NULL),
  ('casey.okafor@example.test', 'Casey Okafor',  'Weekend cyclist and amateur baker.'),
  ('dana.novak@example.test',   'Dana Novak',    NULL),
  ('alex.rivera@example.test',  'Alex Rivera (second account)', NULL),
  ('eli.martin@example.test',   'Eli Martin',    'Writes about board games.'),
  ('blake.chen@example.test',   'Blake Chen (work)', NULL),
  ('fran.silva@example.test',   'Fran Silva',    NULL),
  ('gus.ito@example.test',      'Gus Ito',       'Prefers e-mail receipts.'),
  ('casey.okafor@example.test', 'Casey Okafor (old)', NULL),
  ('hana.kovacs@example.test',  'Hana Kovacs',   NULL),
  ('ivan.moreau@example.test',  'Ivan Moreau',   NULL);

INSERT INTO orders (user_id, total, currency, notes) VALUES
  (1,  42.50, 'USD', 'Gift wrap please.'),
  (1, 120.00, 'USD', 'Leave the parcel with the neighbour at number 14 if nobody answers the door, they have a key.'),
  (2,  19.99, 'EUR', NULL),
  (3,  75.25, 'USD', 'Customer asked for delivery after 6pm only; the building has a concierge desk that closes at 5pm.'),
  (3,  12.00, 'USD', NULL),
  (4, 310.00, 'GBP', 'Corporate order, invoice to be sent to accounts payable with the purchase order reference attached.'),
  (5,   8.75, 'USD', NULL),
  (6,  55.00, 'EUR', 'Fragile'),
  (7,  23.40, 'USD', NULL),
  (8, 199.99, 'USD', 'Substitution allowed: any colour of the same model is fine, but not the extended warranty bundle.'),
  (9,  64.10, 'EUR', NULL),
  (10, 15.00, 'USD', NULL),
  (11, 88.88, 'USD', 'No notes'),
  (12, 27.30, 'GBP', NULL);

INSERT INTO payments (order_id, amount, method, reference, paid_at) VALUES
  (1,  42.50, 'card',          'PAY-0001', now()),
  (2, 120.00, 'bank_transfer', 'PAY-0002', now()),
  (3,  19.99, 'wallet',        'PAY-0003', now()),
  (4,  75.25, 'card',          'PAY-0004', now()),
  (6, 310.00, 'bank_transfer', 'PAY-0005', now()),
  (8,  55.00, 'card',          'PAY-0006', now()),
  (10, 199.99,'card',          'PAY-0007', now());

INSERT INTO audit_log (user_id, action) VALUES
  (1, 'user.login'),
  (2, 'user.login'),
  (3, 'order.created'),
  (NULL, 'system.startup'),
  (999,  'user.login'),     -- orphan: no such user
  (1000, 'order.created');  -- orphan: no such user
