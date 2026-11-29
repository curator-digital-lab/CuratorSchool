import copy
import math
from collections import defaultdict


class TeamBuilder:
    def __init__(self, mentors, students):
        self.original_mentors = copy.deepcopy(mentors)
        self.original_students = copy.deepcopy(students)
        self.mentors = copy.deepcopy(mentors)
        self.students = copy.deepcopy(students)
        self.days = ['Вторник', 'Четверг', 'Пятница']
        self.max_mentors_per_team = 3
        self.min_mentors_per_team = 1
        self.max_students_per_team = 12
        self.min_students_per_team = 5
        self.max_repeated_institutes = 2
        self.target_students_per_team = 8
        self.max_students_variance = 2
        self.block2_target_students = 5
        self.block2_min_students = 3
        self.block2_max_students = 8

    def _group_by_day(self, people_list):
        grouped = {day: [] for day in self.days}
        for person in people_list:
            if person.get('day') in grouped:
                grouped[person['day']].append(person)
        return grouped

    def _create_initial_teams_block1(self, day_mentors, day_students, day):
        teams = []
        if not day_mentors:
            return teams
        mentors_by_institute = defaultdict(list)
        for m in day_mentors:
            mentors_by_institute[m['institute']].append(m)
        total_mentors = len(day_mentors)
        total_students = len(day_students)
        max_teams = min(
            total_mentors // self.min_mentors_per_team,
            total_students // self.min_students_per_team
        )
        if max_teams == 0:
            return teams
        target_per_team = max(
            self.min_students_per_team,
            min(self.target_students_per_team, math.ceil(total_students / max_teams))
        )
        for team_num in range(max_teams):
            team_mentors = []
            institutes_used = set()
            for inst in list(mentors_by_institute.keys()):
                if len(team_mentors) >= self.max_mentors_per_team:
                    break
                if inst not in institutes_used and mentors_by_institute[inst]:
                    mentor = mentors_by_institute[inst].pop(0)
                    team_mentors.append(mentor)
                    institutes_used.add(inst)
                    day_mentors.remove(mentor)
            if len(team_mentors) < self.min_mentors_per_team:
                day_mentors.extend(team_mentors)
                continue
            teams.append({
                'day': day,
                'institutes': list(institutes_used),
                'mentors': team_mentors,
                'students': []
            })
        return teams

    def _distribute_students_evenly_block1(self, teams, day_students, day):
        if not teams or not day_students:
            return teams, day_students
        students_by_institute = defaultdict(list)
        for student in day_students:
            students_by_institute[student['institute']].append(student)
        total_students = len(day_students)
        target_per_team = max(
            self.min_students_per_team,
            min(self.target_students_per_team, math.ceil(total_students / len(teams)))
        )
        round_num = 0
        while day_students:
            for team in teams:
                if not day_students:
                    break
                if len(team['students']) >= target_per_team + self.max_students_variance:
                    continue
                student_found = False
                for institute, students in list(students_by_institute.items()):
                    if not students:
                        continue
                    current_institute_count = sum(1 for s in team['students']
                                                  if s['institute'] == institute)
                    if current_institute_count < self.max_repeated_institutes:
                        student = students.pop(0)
                        team['students'].append(student)
                        day_students.remove(student)
                        student_found = True
                        break
                if not student_found and day_students:
                    student = day_students.pop(0)
                    team['students'].append(student)
                    for inst, students in students_by_institute.items():
                        if student in students:
                            students.remove(student)
                            break
            round_num += 1
            if round_num > 100:
                break
        return teams, day_students

    def _balance_teams_block1(self, teams, day):
        if len(teams) <= 1:
            return teams
        student_counts = [len(team['students']) for team in teams]
        max_diff = max(student_counts) - min(student_counts)
        if max_diff <= self.max_students_variance:
            return teams
        teams_sorted = sorted(teams, key=lambda t: len(t['students']))
        for i in range(10):
            smallest_team = teams_sorted[0]
            largest_team = teams_sorted[-1]
            small_count = len(smallest_team['students'])
            large_count = len(largest_team['students'])
            if large_count - small_count <= self.max_students_variance:
                break
            student_moved = False
            for student in largest_team['students'][:]:
                institute_count = sum(1 for s in smallest_team['students']
                                      if s['institute'] == student['institute'])
                if institute_count < self.max_repeated_institutes:
                    largest_team['students'].remove(student)
                    smallest_team['students'].append(student)
                    student_moved = True
                    break
            if not student_moved:
                break
            teams_sorted = sorted(teams, key=lambda t: len(t['students']))
        teams = [team for team in teams if len(team['students']) >= self.min_students_per_team]
        return teams

    def _fill_teams_to_target(self, teams, unassigned_students, day):
        if not unassigned_students:
            return teams, unassigned_students
        total_students_assigned = sum(len(team['students']) for team in teams)
        total_students_available = total_students_assigned + len(unassigned_students)
        target_per_team = min(
            self.target_students_per_team,
            math.ceil(total_students_available / len(teams))
        )
        teams_sorted = sorted(teams, key=lambda t: len(t['students']))
        for team in teams_sorted:
            while (len(team['students']) < target_per_team and
                   len(team['students']) < self.max_students_per_team and
                   unassigned_students):
                student_found = False
                for student in unassigned_students[:]:
                    institute_count = sum(1 for s in team['students']
                                          if s['institute'] == student['institute'])
                    if institute_count < self.max_repeated_institutes:
                        team['students'].append(student)
                        unassigned_students.remove(student)
                        student_found = True
                        break
                if not student_found and unassigned_students:
                    student = unassigned_students.pop(0)
                    team['students'].append(student)
        return teams, unassigned_students

    def block1_teams(self):
        mentors_by_day = self._group_by_day(self.mentors)
        students_by_day = self._group_by_day(self.students)
        all_teams = []
        unassigned = {'mentors': [], 'students': []}
        for day in self.days:
            day_mentors = mentors_by_day[day].copy()
            day_students = students_by_day[day].copy()
            if not day_mentors:
                unassigned['students'].extend(day_students)
                continue
            teams = self._create_initial_teams_block1(day_mentors, day_students, day)
            if not teams:
                unassigned['mentors'].extend(day_mentors)
                unassigned['students'].extend(day_students)
                continue
            teams, remaining_students = self._distribute_students_evenly_block1(teams, day_students, day)
            teams = self._balance_teams_block1(teams, day)
            teams, remaining_students = self._fill_teams_to_target(teams, remaining_students, day)
            unassigned['students'].extend(remaining_students)
            unassigned['mentors'].extend(day_mentors)
            all_teams.extend(teams)
        final_teams = []
        for team in all_teams:
            if len(team['students']) >= self.min_students_per_team:
                final_teams.append(team)
            else:
                unassigned['students'].extend(team['students'])
                unassigned['mentors'].extend(team['mentors'])
        return final_teams, unassigned

    def _create_additional_block2_teams(self, teams, unassigned):
        unassigned_mentors_by_day = defaultdict(list)
        unassigned_students_by_day = defaultdict(list)
        for mentor in unassigned['mentors']:
            unassigned_mentors_by_day[mentor['day']].append(mentor)
        for student in unassigned['students']:
            unassigned_students_by_day[student['day']].append(student)
        new_teams = []
        used_mentors = []
        used_students = []
        for day in self.days:
            day_mentors = unassigned_mentors_by_day[day]
            day_students = unassigned_students_by_day[day]
            if not day_mentors or not day_students:
                continue
            mentors_by_institute = defaultdict(list)
            for m in day_mentors:
                mentors_by_institute[m['institute']].append(m)
            students_by_institute = defaultdict(list)
            for s in day_students:
                students_by_institute[s['institute']].append(s)
            for institute in set(mentors_by_institute.keys()) & set(students_by_institute.keys()):
                inst_mentors = mentors_by_institute[institute]
                inst_students = students_by_institute[institute]
                while len(inst_mentors) >= self.min_mentors_per_team and len(inst_students) >= self.block2_min_students:
                    num_mentors = min(2, len(inst_mentors))
                    team_mentors = inst_mentors[:num_mentors]
                    take_students = min(
                        self.block2_target_students,
                        max(self.block2_min_students, len(inst_students))
                    )
                    team_students = inst_students[:take_students]
                    new_teams.append({
                        'day': day,
                        'institute': institute,
                        'mentors': team_mentors,
                        'students': team_students
                    })
                    used_mentors.extend(team_mentors)
                    used_students.extend(team_students)
                    inst_mentors = inst_mentors[num_mentors:]
                    inst_students = inst_students[take_students:]
            remaining_mentors = []
            remaining_students = []
            for inst, mentors_list in mentors_by_institute.items():
                remaining_mentors.extend(mentors_list)
            for inst, students_list in students_by_institute.items():
                remaining_students.extend(students_list)
            while (len(remaining_mentors) >= self.min_mentors_per_team and
                   len(remaining_students) >= self.block2_min_students):
                num_mentors = min(2, len(remaining_mentors))
                team_mentors = remaining_mentors[:num_mentors]
                main_institute = team_mentors[0]['institute']
                same_institute_students = [s for s in remaining_students if s['institute'] == main_institute]
                if same_institute_students:
                    take_students = min(self.block2_target_students, len(same_institute_students))
                    team_students = same_institute_students[:take_students]
                    for student in team_students:
                        remaining_students.remove(student)
                else:
                    take_students = min(self.block2_min_students, len(remaining_students))
                    team_students = remaining_students[:take_students]
                    remaining_students = remaining_students[take_students:]
                new_teams.append({
                    'day': day,
                    'institute': main_institute,
                    'mentors': team_mentors,
                    'students': team_students
                })
                used_mentors.extend(team_mentors)
                used_students.extend(team_students)
                remaining_mentors = remaining_mentors[num_mentors:]
        teams.extend(new_teams)
        if used_mentors:
            unassigned['mentors'] = [m for m in unassigned['mentors'] if m not in used_mentors]
        if used_students:
            unassigned['students'] = [s for s in unassigned['students'] if s not in used_students]
        return teams, unassigned

    def _balance_block2_teams(self, teams):
        if not teams:
            return teams
        teams_by_day_institute = defaultdict(list)
        for team in teams:
            key = (team['day'], team['institute'])
            teams_by_day_institute[key].append(team)
        balanced_teams = []
        for (day, institute), institute_teams in teams_by_day_institute.items():
            if len(institute_teams) <= 1:
                balanced_teams.extend(institute_teams)
                continue
            all_students = []
            for team in institute_teams:
                all_students.extend(team['students'])
                team['students'] = []
            target_size = min(
                self.block2_target_students,
                max(self.block2_min_students, math.ceil(len(all_students) / len(institute_teams)))
            )
            student_index = 0
            for team in institute_teams:
                team_size = min(target_size, len(all_students) - student_index)
                if team_size < self.block2_min_students and student_index > 0:
                    prev_team = institute_teams[institute_teams.index(team) - 1]
                    if len(prev_team['students']) > self.block2_min_students:
                        student_to_move = prev_team['students'].pop()
                        team['students'].append(student_to_move)
                        team_size -= 1
                team['students'].extend(all_students[student_index:student_index + team_size])
                student_index += team_size
            balanced_teams.extend(institute_teams)
        final_teams = []
        for team in balanced_teams:
            if len(team['students']) >= self.block2_min_students:
                final_teams.append(team)
        return final_teams

    def block2_teams(self):
        mentors_by_day = self._group_by_day(self.mentors)
        students_by_day = self._group_by_day(self.students)
        teams = []
        unassigned = {'mentors': [], 'students': []}
        for day in self.days:
            day_mentors = mentors_by_day[day]
            day_students = students_by_day[day]
            if not day_mentors or not day_students:
                unassigned['mentors'].extend(day_mentors)
                unassigned['students'].extend(day_students)
                continue
            mentors_by_institute = defaultdict(list)
            for m in day_mentors:
                mentors_by_institute[m['institute']].append(m)
            students_by_institute = defaultdict(list)
            for s in day_students:
                students_by_institute[s['institute']].append(s)
            for institute in set(mentors_by_institute.keys()) & set(students_by_institute.keys()):
                inst_mentors = mentors_by_institute[institute]
                inst_students = students_by_institute[institute]
                while len(inst_mentors) >= self.min_mentors_per_team and len(inst_students) >= self.block2_min_students:
                    num_mentors = min(2, len(inst_mentors))
                    team_mentors = inst_mentors[:num_mentors]
                    inst_mentors = inst_mentors[num_mentors:]
                    target_students = min(
                        self.block2_target_students,
                        max(self.block2_min_students, len(inst_students))
                    )
                    if len(inst_students) > target_students + self.block2_min_students:
                        team_students = inst_students[:target_students]
                        inst_students = inst_students[target_students:]
                    else:
                        take_students = max(self.block2_min_students,
                                            min(self.block2_max_students, len(inst_students)))
                        team_students = inst_students[:take_students]
                        inst_students = inst_students[take_students:]
                    teams.append({
                        'day': day,
                        'institute': institute,
                        'mentors': team_mentors,
                        'students': team_students
                    })
                unassigned['mentors'].extend(inst_mentors)
                unassigned['students'].extend(inst_students)
            mentor_only_institutes = set(mentors_by_institute.keys()) - set(students_by_institute.keys())
            for institute in mentor_only_institutes:
                unassigned['mentors'].extend(mentors_by_institute[institute])
            student_only_institutes = set(students_by_institute.keys()) - set(mentors_by_institute.keys())
            for institute in student_only_institutes:
                unassigned['students'].extend(students_by_institute[institute])
        teams, unassigned = self._create_additional_block2_teams(teams, unassigned)
        teams = self._balance_block2_teams(teams)
        return teams, unassigned

    def _teams_to_dict(self, teams):
        result = defaultdict(list)
        for team in teams:
            day = team['day']
            institute_info = team.get('institute', team.get('institutes', 'Не указан'))
            result[day].append({
                'institute': institute_info,
                'mentors': [{'full_name': m['full_name'], 'institute': m['institute']} for m in team['mentors']],
                'students': [{'full_name': s['full_name'], 'institute': s['institute']} for s in team['students']]
            })
        return dict(result)

    def run_analysis(self):
        self.mentors = copy.deepcopy(self.original_mentors)
        self.students = copy.deepcopy(self.original_students)
        teams1, unassigned1 = self.block1_teams()
        
        self.mentors = copy.deepcopy(self.original_mentors)
        self.students = copy.deepcopy(self.original_students)
        teams2, unassigned2 = self.block2_teams()
        
        return {
            'block1': self._teams_to_dict(teams1),
            'block2': self._teams_to_dict(teams2),
            'unassigned_block1': {
                'students': [{'full_name': s['full_name'], 'institute': s['institute'], 'day': s['day']} for s in unassigned1['students']],
                'mentors': [{'full_name': m['full_name'], 'institute': m['institute'], 'day': m['day']} for m in unassigned1['mentors']]
            },
            'unassigned_block2': {
                'students': [{'full_name': s['full_name'], 'institute': s['institute'], 'day': s['day']} for s in unassigned2['students']],
                'mentors': [{'full_name': m['full_name'], 'institute': m['institute'], 'day': m['day']} for m in unassigned2['mentors']]
            },
            'stats': {
                'total_students': len(self.original_students),
                'total_mentors': len(self.original_mentors)
            }
        }

