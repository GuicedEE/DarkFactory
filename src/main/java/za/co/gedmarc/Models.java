package za.co.gedmarc;

public enum Models
{
		Astra63(Providers.ChatGPT),
		Sol62(Providers.ChatGPT),
		Terra62(Providers.ChatGPT),
		Claude55(Providers.Claude),
		Sonnet55(Providers.Claude),
		Local(Providers.Local)
		;

		Models(Providers provider)
		{
				this.provider = provider;
		}

		private final Providers provider;

		public enum Providers
		{
				ChatGPT,
				Claude,
				Local
		}

		public enum Effort
		{
				Low,
				Medium,
				High
		}


}
