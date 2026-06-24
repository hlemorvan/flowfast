Feature: Déclenchement d'un workflow via webhook
  En tant que système client, je déclenche un workflow pour qu'il soit exécuté
  de façon asynchrone par Celery, sans bloquer l'appelant.

  Background:
    Given une clé API valide est fournie

  Scenario: Un workflow actif est déclenché avec succès
    Given un workflow actif nommé "Sync CRM"
    When je déclenche ce workflow avec l'événement "user_signup"
    Then la réponse a le statut 202
    And une tâche Celery est déclenchée

  Scenario: Un workflow désactivé est refusé
    Given un workflow désactivé nommé "Sync CRM"
    When je déclenche ce workflow avec l'événement "user_signup"
    Then la réponse a le statut 409
    And aucune tâche Celery n'est déclenchée

  Scenario: Une requête sans clé API est rejetée
    Given aucune clé API n'est fournie
    And un workflow actif nommé "Sync CRM"
    When je déclenche ce workflow avec l'événement "user_signup"
    Then la réponse a le statut 401
    And aucune tâche Celery n'est déclenchée
