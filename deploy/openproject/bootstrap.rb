# Idempotent OpenProject setup for the AI Engineering Platform (run via deploy/openproject/bootstrap.sh).
# Creates a least-privilege bot user, a fresh API token, and the signed webhook to the platform.
require "securerandom"

# Work-package types the platform maps to must be enabled in the projects it creates.
platform_types = ["Task", "Epic", "User story", "Bug"]
missing = platform_types - Type.pluck(:name)
raise "OpenProject is missing types: #{missing.join(', ')}" if missing.any?
Type.where(name: platform_types).find_each { |t| t.update!(is_default: true) unless t.is_default }

role = GlobalRole.find_or_create_by!(name: "AIEP Bot (global)")
role.add_permission!(:add_project) unless role.permissions.include?(:add_project)

bot = User.find_by(login: "aiep-bot")
unless bot
  pw = SecureRandom.base64(48)
  bot = User.new(login: "aiep-bot", firstname: "AIEP", lastname: "Bot",
                 mail: "aiep-bot@example.invalid", admin: false, language: "en")
  bot.password = pw
  bot.password_confirmation = pw
  bot.activate
  bot.save!
end

has_global_role = Member.where(principal: bot, project: nil)
                        .joins(:member_roles).where(member_roles: { role_id: role.id }).exists?
Member.create!(principal: bot, project: nil, roles: [role]) unless has_global_role

# Rotate: one platform token at a time.
Token::API.where(user: bot).destroy_all
token = Token::API.create!(user: bot)

webhook = Webhooks::Webhook.find_or_initialize_by(name: "AI Engineering Platform")
webhook.url = ENV.fetch("AIEP_WEBHOOK_URL")
webhook.secret = ENV.fetch("AIEP_WEBHOOK_SECRET")
webhook.description = "Work package changes -> platform (signed)"
webhook.enabled = true
webhook.all_projects = true
webhook.event_names = %w[work_package:created work_package:updated]
webhook.save!

# OpenProject delays work-package webhooks until its journal aggregation window closes (default 5 min).
# 0 = send immediately, so changes made in OpenProject reach the platform in seconds.
Setting.journal_aggregation_time_minutes = Integer(ENV.fetch("AIEP_JOURNAL_AGGREGATION_MINUTES", "0"))

puts "AIEP_BOT_ID=#{bot.id}"
puts "AIEP_WEBHOOK_ID=#{webhook.id}"
puts "AIEP_API_TOKEN=#{token.plain_value}"
