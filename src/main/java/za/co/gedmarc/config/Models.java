package za.co.gedmarc.config;

public enum Models
{
		Astra63(Providers.ChatGPT, "gpt-6.3-astra"),
		Sol62(Providers.ChatGPT, "gpt-6.2-sol"),
		Terra62(Providers.ChatGPT, "gpt-6.2-terra"),
		Claude55(Providers.Claude, "claude-opus-5-5"),
		Sonnet55(Providers.Claude, "claude-sonnet-5-5"),
		Local(Providers.Local, "local")
		;

		Models(Providers provider, String modelName)
		{
				this.provider = provider;
				this.modelName = modelName;
		}

		private final Providers provider;
		private final String modelName;

		public Providers provider() { return provider; }
		public String modelName() { return modelName; }

		public enum Providers
		{
				ChatGPT,
				Claude,
				Local
		}

		public enum Effort
		{
				Light,
				Medium,
				High;

                public String wireValue() {
                    return this==Light ? "low" : name().toLowerCase(java.util.Locale.ROOT);
                }
		}


}
