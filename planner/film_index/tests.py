import datetime

from django.test import SimpleTestCase

from film_index import constants, matching, normalization


class SplitTitleYearTests(SimpleTestCase):
    def test_title_and_year(self):
        self.assertEqual(
            normalization.split_title_year('Горизонт 1962'),
            ('Горизонт', 1962),
        )

    def test_brackets_and_comma(self):
        self.assertEqual(
            normalization.split_title_year('Горизонт (1962)'),
            ('Горизонт', 1962),
        )
        self.assertEqual(
            normalization.split_title_year('Горизонт, 1962'),
            ('Горизонт', 1962),
        )
        self.assertEqual(
            normalization.split_title_year('Горизонт 1962 г.'),
            ('Горизонт', 1962),
        )
        self.assertEqual(
            normalization.split_title_year('Горизонт. 1962'),
            ('Горизонт', 1962),
        )

    def test_pure_year_is_not_split(self):
        self.assertEqual(normalization.split_title_year('1962'), ('1962', None))
        self.assertEqual(normalization.split_title_year('1917'), ('1917', None))

    def test_four_digit_part_of_title_is_not_a_year(self):
        self.assertEqual(
            normalization.split_title_year('Бегущий по лезвию 2049'),
            ('Бегущий по лезвию 2049', None),
        )

    def test_year_like_part_of_title_is_parsed(self):
        # Обратная сторона эвристики: поиск откатится на полную строку,
        # если с годом ничего не найдено.
        self.assertEqual(
            normalization.split_title_year('Космическая одиссея 2001'),
            ('Космическая одиссея', 2001),
        )

    def test_future_year_is_not_a_year(self):
        future = datetime.date.today().year + 5
        text = f'Горизонт {future}'
        self.assertEqual(normalization.split_title_year(text), (text, None))

    def test_longer_number_is_not_a_year(self):
        self.assertEqual(normalization.split_title_year('21962'), ('21962', None))


class ExtractKinopoiskIdTests(SimpleTestCase):
    def test_bare_id(self):
        self.assertEqual(normalization.extract_kinopoisk_id('44564'), 44564)

    def test_film_url(self):
        self.assertEqual(
            normalization.extract_kinopoisk_id(
                'https://www.kinopoisk.ru/film/44564/'
            ),
            44564,
        )

    def test_series_url_with_social_alias(self):
        self.assertEqual(
            normalization.extract_kinopoisk_id(
                'https://www.kinopoisk.ru/series/1234567/?socialAlias=MTU4NTk5ODA%3D'
            ),
            1234567,
        )

    def test_old_level_url(self):
        self.assertEqual(
            normalization.extract_kinopoisk_id(
                'https://www.kinopoisk.ru/level/1/film/44564/'
            ),
            44564,
        )

    def test_short_url_and_kp_query(self):
        self.assertEqual(
            normalization.extract_kinopoisk_id('film/44564/'),
            44564,
        )
        self.assertEqual(
            normalization.extract_kinopoisk_id(
                'https://www.kinopoisk.ru/index.php?kp_id=44564'
            ),
            44564,
        )

    def test_person_url_is_rejected(self):
        self.assertIsNone(
            normalization.extract_kinopoisk_id(
                'https://www.kinopoisk.ru/name/123456/'
            )
        )

    def test_hd_uuid_is_rejected(self):
        self.assertIsNone(
            normalization.extract_kinopoisk_id(
                'https://hd.kinopoisk.ru/film/abc-def'
            )
        )

    def test_out_of_range_is_rejected(self):
        self.assertIsNone(normalization.extract_kinopoisk_id('0'))
        self.assertIsNone(
            normalization.extract_kinopoisk_id(
                str(normalization.MAX_KP_ID + 1)
            )
        )


def _entry(kp_id, year, country, director):
    director_names = normalization.director_names(director)
    return {
        'kp_id': kp_id,
        'title': 'Горизонт',
        'original_title': '',
        'year': year,
        'countries': normalization.normalize_countries(country),
        'director_names': director_names,
        'director_tokens': normalization.person_tokens(director_names),
        'type': 'film',
        'duration': 100,
        'rating': None,
        'norm_title': 'горизонт',
        'norm_original': '',
    }


class RankEntriesTests(SimpleTestCase):
    """Регрессия на случай «Горизонт 1962»: пустые поля → margin=0."""

    def test_title_only_gives_ties_and_band(self):
        material = {
            'program_type_id': 5,
            'name': 'Горизонт',
            'orig_name': '',
            'production_year': None,
            'production_country': None,
            'director': None,
        }
        entries = [
            _entry(44564, 1962, 'СССР', 'Иосиф Хейфиц'),
            _entry(1000001, 2018, 'Грузия', 'Тинатин Каджришвили'),
        ]
        outcome = matching.rank_entries(matching.build_query(material), entries)
        self.assertEqual(outcome.bucket, constants.BUCKET_BAND)
        self.assertEqual(outcome.runner_up.score, outcome.best.score)
        self.assertEqual(len(outcome.candidates), 2)

    def test_filled_fields_match_correct_film(self):
        material = {
            'program_type_id': 5,
            'name': 'Горизонт',
            'orig_name': '',
            'production_year': '1962',
            'production_country': 'СССР',
            'director': 'Иосиф Хейфиц',
        }
        entries = [
            _entry(44564, 1962, 'СССР', 'Иосиф Хейфиц'),
            _entry(1000001, 2018, 'Грузия', 'Тинатин Каджришвили'),
        ]
        outcome = matching.rank_entries(matching.build_query(material), entries)
        self.assertEqual(outcome.bucket, constants.BUCKET_AUTO_HIGH)
        self.assertEqual(outcome.best.entry['kp_id'], 44564)
        self.assertEqual(outcome.candidates[0].entry['kp_id'], 44564)
